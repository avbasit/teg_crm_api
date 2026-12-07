"""Partner portal accounts: sign-up, email verification, sign-in, sessions, password reset.

Partners are kept apart from staff: their own tables and their own cookie
(``teg_partner_session``), so a partner session can never pass a staff check.
Tokens (sessions and email links) are stored only as SHA-256 hashes.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, conflict, invalid
from app.core.request_context import client_ip, user_agent
from app.core.security import (
    hash_password,
    hash_token,
    needs_rehash,
    new_token,
    password_problems,
    verify_password,
)
from app.models.organization import Organization
from app.models.partners import Partner, PartnerSession, PartnerToken, PartnerUser
from app.repositories.audit_repository import add_audit_log
from app.services import partner_email

INVALID_CREDENTIALS = AppError(
    401, "invalid_credentials", "That email and password don't match. Please try again."
)
TOO_MANY = AppError(
    429, "too_many_requests", "Too many attempts. Please wait a while and try again."
)
SIGNUPS_PER_IP_PER_HOUR = 5
EMAILS_PER_HOUR = 3


@dataclass
class PartnerContext:
    """The signed-in partner: their login, their partner record and the session."""

    user: PartnerUser
    partner: Partner
    session: PartnerSession

    @property
    def partner_id(self) -> uuid.UUID:
        """The only partner this request may touch."""
        return self.partner.id


def _now() -> datetime:
    return datetime.now(UTC)


async def _organization(session: AsyncSession) -> Organization:
    org = await session.scalar(
        select(Organization).where(Organization.slug == get_settings().organization_slug)
    )
    if org is None:
        raise AppError(503, "not_configured", "The organisation is not set up.")
    return org


def _audit(
    session: AsyncSession,
    user: PartnerUser,
    action: str,
    request: Request | None,
    **changes: object,
) -> None:
    add_audit_log(
        session,
        organization_id=user.organization_id,
        actor_user_id=None,
        entity_type="partner_user",
        entity_id=user.id,
        action=action,
        changes={k: [None, v] for k, v in changes.items()} or None,
        request=request,
    )


async def _issue_token(
    session: AsyncSession, user: PartnerUser, purpose: str, lifetime: timedelta
) -> str | None:
    """A new one-time link token, or ``None`` when too many were sent this hour."""
    since = _now() - timedelta(hours=1)
    recent = await session.scalar(
        select(func.count())
        .select_from(PartnerToken)
        .where(
            PartnerToken.partner_user_id == user.id,
            PartnerToken.purpose == purpose,
            PartnerToken.created_at >= since,
        )
    )
    if (recent or 0) >= EMAILS_PER_HOUR:
        return None
    token = new_token()
    session.add(
        PartnerToken(
            partner_user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=_now() + lifetime,
        )
    )
    return token


async def _send_verification(session: AsyncSession, user: PartnerUser) -> None:
    token = await _issue_token(
        session, user, "verify_email", timedelta(hours=get_settings().partner_verify_hours)
    )
    if token is None:
        return
    await partner_email.send(
        session,
        organization_id=user.organization_id,
        to=user.email,
        template="partner_verify_email",
        subject="Confirm your email for the TEG Partner Portal",
        paragraphs=[
            "Thank you for applying to become a TEG partner.",
            "Please confirm your email address to continue your application. "
            "The link works for 48 hours. "
            "You can use it to come back to your application at any time.",
        ],
        link=("Confirm my email", partner_email.web_link(f"/partner/verify?token={token}")),
    )


async def signup(session: AsyncSession, request: Request, email: str, password: str) -> None:
    """Create a draft partner and its login, and send the verification link.

    Raises:
        AppError: 409 email already registered, 422 weak password, 429 too many sign-ups.
    """
    email = email.strip().lower()
    problems = password_problems(password, username=email.split("@")[0])
    if problems:
        raise invalid("weak_password", " ".join(problems))
    ip = client_ip(request)
    if ip:
        recent = await session.scalar(
            select(func.count())
            .select_from(PartnerUser)
            .where(
                PartnerUser.signup_ip == ip, PartnerUser.created_at >= _now() - timedelta(hours=1)
            )
        )
        if (recent or 0) >= SIGNUPS_PER_IP_PER_HOUR:
            raise TOO_MANY
    if await session.scalar(select(PartnerUser.id).where(PartnerUser.email == email)):
        raise conflict(
            "email_taken", "An account with this email already exists. Please sign in instead."
        )

    org = await _organization(session)
    number = await session.scalar(text("SELECT nextval('partner_code_seq')"))
    partner = Partner(
        organization_id=org.id, code=f"P-{number:04d}", contact_email=email, address={}
    )
    session.add(partner)
    await session.flush()
    user = PartnerUser(
        organization_id=org.id,
        partner_id=partner.id,
        email=email,
        password_hash=hash_password(password),
        signup_ip=ip,
    )
    session.add(user)
    await session.flush()
    _audit(session, user, "partner_signup", request, partner_code=partner.code)
    await _send_verification(session, user)
    await session.commit()


async def resend_verification(session: AsyncSession, email: str) -> None:
    """Send the verification link again (silently does nothing for unknown emails)."""
    user = await session.scalar(
        select(PartnerUser).where(PartnerUser.email == email.strip().lower())
    )
    if user is None or user.status != "pending_verification":
        return
    await _send_verification(session, user)
    await session.commit()


async def _use_token(session: AsyncSession, token: str, purpose: str) -> PartnerUser:
    row = await session.scalar(
        select(PartnerToken).where(
            PartnerToken.token_hash == hash_token(token), PartnerToken.purpose == purpose
        )
    )
    if row is None or row.used_at is not None or row.expires_at <= _now():
        raise invalid(
            "link_expired", "This link has expired or was already used. Please ask for a new one."
        )
    row.used_at = _now()
    user = await session.get(PartnerUser, row.partner_user_id)
    if user is None or user.status == "disabled":
        raise invalid(
            "link_expired", "This link has expired or was already used. Please ask for a new one."
        )
    return user


async def _open_session(
    session: AsyncSession, request: Request, user: PartnerUser
) -> tuple[PartnerContext, str]:
    settings = get_settings()
    now = _now()
    token = new_token()
    row = PartnerSession(
        partner_user_id=user.id,
        token_hash=hash_token(token),
        user_agent=user_agent(request),
        ip_address=client_ip(request),
        expires_at=now + timedelta(hours=settings.partner_session_hours),
        created_at=now,
    )
    session.add(row)
    user.last_login_at = now
    await session.flush()
    partner = await session.get(Partner, user.partner_id)
    assert partner is not None
    return PartnerContext(user=user, partner=partner, session=row), token


async def verify_email(
    session: AsyncSession, request: Request, token: str
) -> tuple[PartnerContext, str]:
    """Confirm the email from the link and sign the partner in."""
    user = await _use_token(session, token, "verify_email")
    if user.status == "pending_verification":
        user.status = "active"
        user.email_verified_at = _now()
        _audit(session, user, "partner_email_verified", request)
    context, raw = await _open_session(session, request, user)
    await session.commit()
    return context, raw


async def login(
    session: AsyncSession, request: Request, email: str, password: str
) -> tuple[PartnerContext, str]:
    """Check the email and password and open a session (5 failures lock for 15 minutes).

    Raises:
        AppError: 401 bad credentials, 423 locked, 403 email not verified or login disabled.
    """
    settings = get_settings()
    now = _now()
    user = await session.scalar(
        select(PartnerUser).where(PartnerUser.email == email.strip().lower())
    )
    if user is None:
        verify_password(password, None)  # same work either way: no account probing
        raise INVALID_CREDENTIALS
    if user.locked_until and user.locked_until > now:
        minutes = max(1, int((user.locked_until - now).total_seconds() // 60) + 1)
        raise AppError(
            423, "account_locked", f"Too many failed attempts. Try again in {minutes} minute(s)."
        )
    if not verify_password(password, user.password_hash):
        user.failed_login_count += 1
        if user.failed_login_count >= settings.login_max_failures:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_login_count = 0
            _audit(session, user, "partner_locked", request)
        await session.commit()
        raise INVALID_CREDENTIALS
    if user.status == "pending_verification":
        raise AppError(
            403,
            "email_not_verified",
            "Please confirm your email first. We can send the link again.",
        )
    if user.status == "disabled":
        raise AppError(
            403, "account_inactive", "This partner login is disabled. Please contact TEG."
        )
    user.failed_login_count = 0
    user.locked_until = None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    context, raw = await _open_session(session, request, user)
    await session.commit()
    return context, raw


async def authenticate(session: AsyncSession, token: str) -> PartnerContext | None:
    """Resolve the partner cookie, sliding the expiry on activity (7-day hard limit)."""
    settings = get_settings()
    now = _now()
    row = await session.scalar(
        select(PartnerSession).where(
            PartnerSession.token_hash == hash_token(token),
            PartnerSession.revoked_at.is_(None),
            PartnerSession.expires_at > now,
        )
    )
    if row is None:
        return None
    user = await session.get(PartnerUser, row.partner_user_id)
    if user is None or user.status != "active":
        return None
    partner = await session.get(Partner, user.partner_id)
    if partner is None:
        return None
    hard_limit = row.created_at + timedelta(days=settings.partner_session_max_days)
    window = timedelta(hours=settings.partner_session_hours)
    if row.expires_at - now < window / 2 and row.expires_at < hard_limit:
        row.expires_at = min(now + window, hard_limit)
        await session.commit()
    return PartnerContext(user=user, partner=partner, session=row)


async def logout(session: AsyncSession, context: PartnerContext) -> None:
    """End this session."""
    context.session.revoked_at = _now()
    await session.commit()


async def forgot_password(session: AsyncSession, email: str) -> None:
    """Email a reset link (silently does nothing for unknown emails)."""
    user = await session.scalar(
        select(PartnerUser).where(PartnerUser.email == email.strip().lower())
    )
    if user is None or user.status == "disabled":
        return
    minutes = get_settings().partner_reset_minutes
    token = await _issue_token(session, user, "reset_password", timedelta(minutes=minutes))
    if token is None:
        return
    await partner_email.send(
        session,
        organization_id=user.organization_id,
        to=user.email,
        template="partner_reset_password",
        subject="Reset your TEG Partner Portal password",
        paragraphs=[
            "Someone asked to reset the password for your TEG Partner Portal account.",
            f"If it was you, use the button below within {minutes} minutes. "
            "If not, you can ignore this email.",
        ],
        link=("Choose a new password", partner_email.web_link(f"/partner/reset?token={token}")),
    )
    await session.commit()


async def reset_password(
    session: AsyncSession, request: Request, token: str, password: str
) -> None:
    """Set a new password from a reset link and sign out every session."""
    user = await _use_token(session, token, "reset_password")
    problems = password_problems(password, username=user.email.split("@")[0])
    if problems:
        raise invalid("weak_password", " ".join(problems))
    now = _now()
    user.password_hash = hash_password(password)
    user.failed_login_count = 0
    user.locked_until = None
    if user.status == "pending_verification":  # the link proves they own the inbox
        user.status, user.email_verified_at = "active", now
    await session.execute(
        update(PartnerSession)
        .where(PartnerSession.partner_user_id == user.id, PartnerSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    _audit(session, user, "partner_password_reset", request)
    await session.commit()
