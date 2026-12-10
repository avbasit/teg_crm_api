"""Partner bank details (for paying commission).

The partner enters them once, after their partnership is active. From then on only a
Super Admin can change them (a common fraud route is a "please update our bank account"
request), and the partner is emailed whenever TEG changes them. Super Admins and
Administrators see the full details; other B2B staff see the account numbers masked.
Audit entries never store full account numbers.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, forbidden, invalid, not_found
from app.models.partners import Partner
from app.repositories.audit_repository import add_audit_log
from app.services import partner_email
from app.services.access import CurrentUser
from app.services.partner_auth_service import PartnerContext

FIELDS = (
    "account_name",
    "bank_name",
    "bank_country",
    "currency",
    "iban",
    "account_number",
    "swift",
    "branch_address",
)
SECRET = ("iban", "account_number")
FULL_VIEW_ROLES = {"super_admin", "administrator"}


def _now() -> datetime:
    return datetime.now(UTC)


def _iban_ok(iban: str) -> bool:
    """ISO 13616 check: move the first four characters to the end, letters to numbers, mod 97."""
    if not (15 <= len(iban) <= 34) or not iban[:2].isalpha() or not iban[2:4].isdigit():
        return False
    moved = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in moved)
    return int(digits) % 97 == 1


def clean(data: dict[str, Any]) -> dict[str, str | None]:
    """Normalise and check the details (IBAN checksum, SWIFT shape, currency code)."""
    out: dict[str, str | None] = {k: (str(data.get(k) or "").strip() or None) for k in FIELDS}
    for key in ("iban", "account_number", "swift"):
        if out[key]:
            out[key] = "".join(out[key].split()).upper()  # type: ignore[union-attr]
    out["currency"] = (out["currency"] or "").upper() or None
    for key, label in (
        ("account_name", "the account holder's name"),
        ("bank_name", "the bank's name"),
        ("bank_country", "the bank's country"),
        ("currency", "the account currency"),
        ("swift", "the SWIFT / BIC code"),
    ):
        if not out[key]:
            raise invalid("bank_incomplete", f"Enter {label}.")
    if not (out["iban"] or out["account_number"]):
        raise invalid("bank_incomplete", "Enter the IBAN or the account number.")
    if out["iban"] and not _iban_ok(out["iban"]):
        raise invalid("invalid_iban", "That IBAN isn't valid. Please check it.")
    swift = out["swift"] or ""
    if len(swift) not in (8, 11) or not swift.isalnum() or not swift[:6].isalpha():
        raise invalid("invalid_swift", "A SWIFT / BIC code has 8 or 11 letters and digits.")
    if len(out["currency"] or "") != 3 or not (out["currency"] or "").isalpha():
        raise invalid("invalid_currency", "Use a 3-letter currency code, e.g. AED or USD.")
    return out


def _mask(value: str | None) -> str | None:
    return f"•••• {value[-4:]}" if value else None


def masked(details: dict[str, Any] | None) -> dict[str, Any] | None:
    """The details with account numbers hidden except the last four characters."""
    if not details:
        return None
    return {**details, **{k: _mask(details.get(k)) for k in SECRET}}


def sees_full(current: CurrentUser) -> bool:
    """Super Admins and Administrators see full account numbers."""
    return any(role.key in FULL_VIEW_ROLES for role in current.user.roles)


def out(partner: Partner, *, full: bool) -> dict[str, Any] | None:
    """Bank details for a response."""
    if not partner.bank_details:
        return None
    details = partner.bank_details if full else masked(partner.bank_details)
    return {**(details or {}), "masked": not full}


async def partner_set(
    session: AsyncSession, request: Request, context: PartnerContext, data: dict[str, Any]
) -> None:
    """The partner enters their bank details, once, after activation."""
    partner = context.partner
    if partner.status != "active":
        raise AppError(
            409, "not_active", "You can add bank details once your partnership is active."
        )
    if partner.bank_details:
        raise AppError(
            409,
            "bank_locked",
            "Your bank details are already on file. To change them, please contact TEG.",
        )
    details = clean(data)
    partner.bank_details, partner.bank_details_at = details, _now()
    partner.bank_details_by_partner_user_id, partner.bank_details_by_user_id = context.user.id, None
    add_audit_log(
        session,
        organization_id=partner.organization_id,
        actor_user_id=None,
        entity_type="partner",
        entity_id=partner.id,
        action="bank_details_added",
        changes={"bank_details": [None, masked(details)], "by": [None, context.user.email]},
        request=request,
    )
    await session.commit()


async def staff_set(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    partner_id: uuid.UUID,
    data: dict[str, Any],
) -> Partner:
    """A Super Admin adds or changes a partner's bank details; the partner is emailed."""
    if not current.is_super_admin:
        raise forbidden("Only a Super Admin can change bank details.")
    partner = await session.get(Partner, partner_id)
    if partner is None or partner.organization_id != current.organization_id:
        raise not_found("Partner")
    details = clean(data)
    before = masked(partner.bank_details)
    partner.bank_details, partner.bank_details_at = details, _now()
    partner.bank_details_by_user_id, partner.bank_details_by_partner_user_id = current.user.id, None
    add_audit_log(
        session,
        organization_id=partner.organization_id,
        actor_user_id=current.user.id,
        entity_type="partner",
        entity_id=partner.id,
        action="bank_details_changed",
        changes={"bank_details": [before, masked(details)]},
        request=request,
    )
    from app.services.b2b_service import login_email

    to = await login_email(session, partner.id)
    if to:
        account = details["iban"] or details["account_number"] or ""
        await partner_email.send(
            session,
            organization_id=partner.organization_id,
            to=to,
            template="partner_bank_changed",
            subject="Your bank details were updated by TEG",
            paragraphs=[
                "TEG has updated the bank details on your partner account: "
                f"{details['bank_name']}, account ending {account[-4:]}.",
                "If you didn't ask for this change, contact TEG straight away.",
            ],
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )
    await session.commit()
    return partner
