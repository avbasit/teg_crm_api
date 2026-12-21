"""Two-step sign-in for staff (PR-SEC1, decided 13 and 21 Dec 2026).

- An authenticator app (Google or Microsoft Authenticator): TOTP, 6 digits, 30-second steps
  (RFC 6238), one step of clock drift either way, each step usable once.
- 10 one-time recovery codes, shown once; only their SHA-256 is kept.
- "Trust this device for 30 days": a random cookie, only its SHA-256 is kept.
- A Super Admin resets a lost phone (Settings > Security): the secret, codes and trusted
  devices are cleared and the user's sessions end.
- Grace period: until ``organizations.settings.security.two_factor_required_from`` staff may
  sign in without it; from then on they must set it up before using the CRM.
- Partners have no two-step sign-in.
"""

import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import segno
from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, forbidden, invalid, not_found
from app.core.request_context import client_ip, user_agent
from app.core.security import hash_token, new_token
from app.models.identity import TrustedDevice, User
from app.models.organization import Organization
from app.repositories import identity_repository
from app.repositories.audit_repository import add_audit_log, add_auth_event
from app.schemas.auth import (
    RecoveryCodes,
    SecuritySettings,
    StaffTwoFactor,
    TwoFactorSetup,
    TwoFactorStatus,
)
from app.services.access import CurrentUser

ISSUER = "TEG CRM"
STEP_SECONDS = 30
DIGITS = 6
DRIFT_STEPS = 1
RECOVERY_COUNT = 10
TRUST_DAYS = 30
CHALLENGE_SECONDS = 600
TRUST_COOKIE = "teg_trusted_device"
CHALLENGE_COOKIE = "teg_2fa"
SECURITY_MENU = "settings.security"
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
_CACHE_SECONDS = 60
_deadlines: dict[uuid.UUID, tuple[float, datetime | None]] = {}

SETUP_REQUIRED = AppError(
    403, "two_factor_setup_required", "Set up two-step sign-in to keep using the CRM."
)
WRONG_CODE = AppError(
    401, "invalid_code", "That code isn't right. Check the time on your phone and try again."
)


class CodeRequired(Exception):  # noqa: N818 - a signal, not a failure
    """The password was right; the authenticator code comes next."""

    def __init__(self, challenge: str) -> None:
        """Carry the signed challenge (set as a short-lived cookie)."""
        super().__init__("two_factor_required")
        self.challenge = challenge


def _now() -> datetime:
    return datetime.now(UTC)


# --- Signing ---------------------------------------------------------------------------------


def _key() -> bytes:
    settings = get_settings()
    if settings.integrations_secret_key:
        return settings.integrations_secret_key.encode()
    if settings.app_env == "local":
        return b"local-development"
    raise AppError(503, "not_configured", "Two-step sign-in needs INTEGRATIONS_SECRET_KEY.")


def challenge_for(user: User) -> str:
    """A signed, expiring note that ``user`` got their password right."""
    body = f"{user.id}.{int(time.time()) + CHALLENGE_SECONDS}"
    signature = hmac.new(_key(), f"2fa:{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def read_challenge(token: str | None) -> uuid.UUID | None:
    """The user a challenge was made for, if it is genuine and not expired."""
    if not token or token.count(".") != 2:
        return None
    user_id, expires, signature = token.split(".")
    expected = hmac.new(_key(), f"2fa:{user_id}.{expires}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        if int(expires) < time.time():
            return None
        return uuid.UUID(user_id)
    except ValueError:
        return None


# --- Codes -----------------------------------------------------------------------------------


def new_secret() -> str:
    """A random 160-bit secret, base32 (what authenticator apps read)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, step: int) -> str:
    """The code for one 30-second step (RFC 6238 / RFC 4226)."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def step_of(moment: datetime) -> int:
    """The 30-second step a moment falls in."""
    return int(moment.timestamp()) // STEP_SECONDS


def matching_step(secret: str, code: str, now: datetime, after: int | None = None) -> int | None:
    """The step ``code`` belongs to (within the drift), or None; steps <= ``after`` are used."""
    code = "".join(c for c in code if c.isdigit())
    if len(code) != DIGITS:
        return None
    current = step_of(now)
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if after is not None and step <= after:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def _normal(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def hash_recovery(code: str) -> str:
    """What is kept of a recovery code."""
    return hashlib.sha256(_normal(code).encode()).hexdigest()


def new_recovery_codes() -> list[str]:
    """10 codes like ``K7QM2-XW9FD``."""
    codes = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def looks_like_recovery(code: str) -> bool:
    """Recovery codes have letters; authenticator codes are 6 digits."""
    return any(c.isalpha() for c in code) or len(_normal(code)) == 10


def check_code(user: User, code: str, now: datetime) -> str | None:
    """``totp`` or ``recovery`` if the code is right (and marks it used), else None."""
    if not user.totp_secret:
        return None
    if looks_like_recovery(code):
        hashed = hash_recovery(code)
        if hashed in (user.recovery_code_hashes or []):
            user.recovery_code_hashes = [h for h in user.recovery_code_hashes if h != hashed]
            return "recovery"
        return None
    step = matching_step(user.totp_secret, code, now, after=user.totp_last_step)
    if step is None:
        return None
    user.totp_last_step = step
    return "totp"


def otpauth_uri(secret: str, username: str) -> str:
    """What the QR code holds."""
    label = quote(f"{ISSUER}:{username}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def qr_svg(text: str) -> str:
    """A QR code as SVG markup."""
    buffer = io.BytesIO()
    segno.make(text, error="m").save(buffer, kind="svg", scale=5, border=2, xmldecl=False)
    return buffer.getvalue().decode()


# --- The deadline ----------------------------------------------------------------------------


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def required_from(session: AsyncSession, organization_id: uuid.UUID) -> datetime | None:
    """When staff must have two-step sign-in (cached for a minute)."""
    cached = _deadlines.get(organization_id)
    if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
        return cached[1]
    settings = await session.scalar(
        select(Organization.settings).where(Organization.id == organization_id)
    )
    value = _parse(((settings or {}).get("security") or {}).get("two_factor_required_from"))
    _deadlines[organization_id] = (time.monotonic(), value)
    return value


async def setup_required(session: AsyncSession, user: User) -> bool:
    """Past the deadline and not set up."""
    if user.totp_enabled_at:
        return False
    deadline = await required_from(session, user.organization_id)
    return deadline is not None and _now() >= deadline


async def status_of(session: AsyncSession, user: User) -> TwoFactorStatus:
    """For ``/auth/me``."""
    deadline = await required_from(session, user.organization_id)
    enabled = user.totp_enabled_at is not None
    return TwoFactorStatus(
        enabled=enabled,
        enabled_at=user.totp_enabled_at,
        required_from=deadline,
        setup_required=not enabled and deadline is not None and _now() >= deadline,
        recovery_codes_left=len(user.recovery_code_hashes or []) if enabled else 0,
    )


# --- Trusted devices -------------------------------------------------------------------------


async def use_trusted_device(session: AsyncSession, user: User, token: str | None) -> bool:
    """Whether this browser is trusted for ``user`` (and note it was used)."""
    if not token:
        return False
    now = _now()
    device = await session.scalar(
        select(TrustedDevice).where(
            TrustedDevice.token_hash == hash_token(token),
            TrustedDevice.user_id == user.id,
            TrustedDevice.expires_at > now,
        )
    )
    if device is None:
        return False
    device.last_used_at = now
    return True


def trust_device(session: AsyncSession, request: Request, user: User) -> str:
    """Trust this browser for 30 days; returns the cookie value."""
    now = _now()
    token = new_token()
    session.add(
        TrustedDevice(
            user_id=user.id,
            token_hash=hash_token(token),
            user_agent=user_agent(request),
            ip_address=client_ip(request),
            created_at=now,
            expires_at=now + timedelta(days=TRUST_DAYS),
        )
    )
    return token


async def forget_devices(session: AsyncSession, request: Request, current: CurrentUser) -> int:
    """Stop trusting every browser of the signed-in user."""
    result = await session.execute(
        delete(TrustedDevice).where(TrustedDevice.user_id == current.user.id)
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="user",
        entity_id=current.user.id,
        action="trusted_devices_forgotten",
        changes={"count": result.rowcount},  # type: ignore[attr-defined]
        request=request,
    )
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


# --- Setting it up ---------------------------------------------------------------------------


async def start_setup(session: AsyncSession, current: CurrentUser) -> TwoFactorSetup:
    """A new secret to scan (it replaces the current one only once a code from it is entered)."""
    user = current.user
    secret = new_secret()
    user.totp_pending_secret = secret
    await session.commit()
    uri = otpauth_uri(secret, user.username)
    return TwoFactorSetup(
        secret=" ".join(secret[i : i + 4] for i in range(0, len(secret), 4)),
        uri=uri,
        qr_svg=qr_svg(uri),
        replacing=user.totp_enabled_at is not None,
    )


async def enable(
    session: AsyncSession, request: Request, current: CurrentUser, code: str
) -> RecoveryCodes:
    """Check a code from the newly scanned secret, switch it on, and hand out recovery codes."""
    user = current.user
    await session.refresh(user, ["totp_pending_secret"])
    if not user.totp_pending_secret:
        raise invalid("no_setup", "Start again: scan a new QR code.")
    now = _now()
    step = matching_step(user.totp_pending_secret, code, now)
    if step is None:
        raise invalid("invalid_code", WRONG_CODE.detail)
    replacing = user.totp_enabled_at is not None
    codes = new_recovery_codes()
    user.totp_secret, user.totp_pending_secret = user.totp_pending_secret, None
    user.totp_enabled_at, user.totp_last_step = now, step
    user.recovery_code_hashes = [hash_recovery(c) for c in codes]
    add_auth_event(
        session,
        event_type="two_factor_enabled",
        request=request,
        organization_id=user.organization_id,
        user_id=user.id,
        meta={"replaced": replacing},
    )
    add_audit_log(
        session,
        organization_id=user.organization_id,
        actor_user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        action="two_factor_changed" if replacing else "two_factor_enabled",
        request=request,
    )
    await session.commit()
    return RecoveryCodes(codes=codes)


async def new_codes(
    session: AsyncSession, request: Request, current: CurrentUser, code: str
) -> RecoveryCodes:
    """Replace the recovery codes (needs a code from the app)."""
    user = current.user
    if not user.totp_secret:
        raise invalid("not_enabled", "Set up two-step sign-in first.")
    step = matching_step(user.totp_secret, code, _now(), after=user.totp_last_step)
    if step is None:
        raise invalid("invalid_code", WRONG_CODE.detail)
    user.totp_last_step = step
    codes = new_recovery_codes()
    user.recovery_code_hashes = [hash_recovery(c) for c in codes]
    add_audit_log(
        session,
        organization_id=user.organization_id,
        actor_user_id=user.id,
        entity_type="user",
        entity_id=user.id,
        action="recovery_codes_replaced",
        request=request,
    )
    await session.commit()
    return RecoveryCodes(codes=codes)


# --- Settings > Security ---------------------------------------------------------------------


async def overview(session: AsyncSession, current: CurrentUser) -> SecuritySettings:
    """The deadline and who has two-step sign-in."""
    now = _now()
    users = (
        await session.scalars(
            select(User)
            .where(
                User.organization_id == current.organization_id,
                User.archived_at.is_(None),
                User.status.in_(("active", "invited")),
            )
            .order_by(User.full_name)
        )
    ).unique()
    devices = dict(
        (
            await session.execute(
                select(TrustedDevice.user_id, func.count())
                .where(TrustedDevice.expires_at > now)
                .group_by(TrustedDevice.user_id)
            )
        ).all()
    )
    return SecuritySettings(
        two_factor_required_from=await required_from(session, current.organization_id),
        can_edit=current.can(SECURITY_MENU, "edit"),
        staff=[
            StaffTwoFactor(
                id=u.id,
                full_name=u.full_name,
                username=u.username,
                role=u.role.name,
                enabled_at=u.totp_enabled_at,
                recovery_codes_left=len(u.recovery_code_hashes or []) if u.totp_enabled_at else 0,
                trusted_devices=int(devices.get(u.id, 0)),
                last_login_at=u.last_login_at,
            )
            for u in users
        ],
    )


async def set_deadline(
    session: AsyncSession, request: Request, current: CurrentUser, when: datetime
) -> SecuritySettings:
    """Move the date from which two-step sign-in is required."""
    if not current.can(SECURITY_MENU, "edit"):
        raise forbidden("Only a Super Admin changes this.")
    org = await session.get(Organization, current.organization_id, populate_existing=True)
    if org is None:
        raise not_found("Organisation")
    moment = when if when.tzinfo else when.replace(tzinfo=UTC)
    before = (org.settings.get("security") or {}).get("two_factor_required_from")
    value = moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    org.settings = {**org.settings, "security": {**(org.settings.get("security") or {}),
                                                  "two_factor_required_from": value}}  # fmt: skip
    add_audit_log(
        session,
        organization_id=org.id,
        actor_user_id=current.user.id,
        entity_type="organization",
        entity_id=org.id,
        action="two_factor_deadline_set",
        changes={"two_factor_required_from": [before, value]},
        request=request,
    )
    await session.commit()
    _deadlines.pop(org.id, None)
    return await overview(session, current)


async def reset(
    session: AsyncSession, request: Request, current: CurrentUser, user_id: uuid.UUID
) -> SecuritySettings:
    """A lost phone: clear the user's two-step sign-in and trusted devices, end their sessions."""
    if not current.can(SECURITY_MENU, "edit"):
        raise forbidden("Only a Super Admin resets two-step sign-in.")
    user = await session.get(User, user_id, populate_existing=True)
    if user is None or user.organization_id != current.organization_id:
        raise not_found("User")
    if user.id == current.user.id:
        raise invalid("own_reset", "Ask another Super Admin to reset your own two-step sign-in.")
    now = _now()
    user.totp_secret, user.totp_pending_secret, user.totp_enabled_at = None, None, None
    user.totp_last_step, user.recovery_code_hashes = None, []
    await session.execute(delete(TrustedDevice).where(TrustedDevice.user_id == user.id))
    await identity_repository.revoke_user_sessions(session, user.id, now)
    add_auth_event(
        session,
        event_type="two_factor_reset",
        request=request,
        organization_id=user.organization_id,
        user_id=user.id,
        meta={"by": str(current.user.id)},
    )
    add_audit_log(
        session,
        organization_id=user.organization_id,
        actor_user_id=current.user.id,
        entity_type="user",
        entity_id=user.id,
        action="two_factor_reset",
        changes={"full_name": [None, user.full_name]},
        request=request,
    )
    await session.commit()
    return await overview(session, current)
