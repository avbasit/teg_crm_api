"""Partner commission on processing files (decided 21 Dec 2026).

The rules follow the signed B2B agreements (clause 7), not a trigger stage:

- The file's partner earns commission only on **TEG professional fee** money actually received.
  Each TEG fee payment received earns a matching commission instalment from the partner's
  Annex 1 rate for the file's programme: a percentage of that payment, or a share of a fixed
  amount (split across the file's TEG fee instalments, the last one taking the remainder).
- The rate comes from the Annex 1 version **in force when the client was registered**
  (clause 7.4: a new structure applies only to referrals made after it takes effect).
- A commission instalment is due **15 business days** after the payment was received.
- A TEG fee refund paid to the client **claws back** the matching share (a negative row).
  A refused or withdrawn file keeps its commission (no refund, no clawback).
- Finance (``processing.payments`` A) approves, records as paid, or reverses with a reason.
  Rows follow the payments by themselves: undoing a payment removes commission not yet
  approved; an approved one is reversed; a paid one stays (shown as no longer backed).
  Commission Finance reversed by hand is never created again for that payment.
- Partners see their own commission (amounts and status) in the Partner Portal.
"""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import invalid, not_found
from app.models.identity import User
from app.models.leads import Lead
from app.models.partners import (
    AgreementAnnex,
    AgreementCommission,
    Partner,
    PartnerAgreement,
    PartnerClientRegistration,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.models.processing import FileCommission, FilePayment, ProcessingFile
from app.schemas.processing import NamedRef
from app.schemas.processing_money import (
    CommissionOut,
    CommissionPaidIn,
    CommissionQueue,
    CommissionQueueItem,
    CommissionTerms,
    CommissionView,
    EarningTotal,
    FileCommissionOut,
    FileMoneyOut,
    PartnerEarning,
    PartnerEarnings,
    QueueFile,
)
from app.schemas.users import UserRef
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_money import (
    CENT,
    QUEUE_LIMIT,
    ZERO,
    Rates,
    _audit,
    _not_signed_off,
    _payments,
    _require,
    allowed,
    load_rates,
    money_of,
    money_text,
    today,
)
from app.services.processing_service import _activity, _scoped, get_file

ENGAGEMENT_LABEL = {
    "b2b_collaborator": "B2B Collaborator",
    "submission_agent": "Submission Agent",
}
PAYOUT_BUSINESS_DAYS = 15
UNDONE = "The client payment it came from was undone or removed."
PAID_DAYS = 90


def add_business_days(start: date, days: int) -> date:
    """``days`` working days after ``start`` (Monday to Friday, the UAE working week)."""
    day = start
    while days > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days -= 1
    return day


# --- Which rate applies ---------------------------------------------------------------------


@dataclass
class Terms:
    """The partner's commission rate for one file."""

    partner_id: uuid.UUID
    partner_name: str
    engagement_type: str | None = None
    agreement_reference: str | None = None
    annex: AgreementAnnex | None = None
    rate_type: str | None = None
    rate_value: Decimal | None = None
    currency: str | None = None
    problem: str | None = None

    @property
    def earns(self) -> bool:
        """Whether there is a rate to apply."""
        return self.problem is None and self.rate_type in ("percent", "fixed")

    def text(self) -> str:
        """The rate in words, or why no commission is earned."""
        if self.problem:
            return self.problem
        return rate_text(self.rate_type or "", self.rate_value or ZERO, self.currency)

    def out(self) -> CommissionTerms:
        """As the API shows it."""
        return CommissionTerms(
            partner=NamedRef(id=self.partner_id, name=self.partner_name),
            engagement_type=ENGAGEMENT_LABEL.get(self.engagement_type or "", self.engagement_type),
            agreement_reference=self.agreement_reference,
            annex_version=self.annex.version if self.annex else None,
            rate_type=self.rate_type if self.earns else None,  # type: ignore[arg-type]
            rate_value=self.rate_value if self.earns else None,
            currency=self.currency if self.earns else None,
            text=self.text(),
            earns=self.earns,
        )


def rate_text(rate_type: str, rate_value: Decimal, currency: str | None) -> str:
    """``10% of each TEG fee payment`` / ``USD 1,500.00, split across the TEG fee payments``."""
    if rate_type == "percent":
        return f"{Decimal(rate_value).normalize():f}% of each TEG fee payment"
    return (
        f"{money_text(Decimal(rate_value), currency or 'AED')}, split across the TEG fee payments"
    )


async def _engagement_for(
    session: AsyncSession, file: ProcessingFile
) -> tuple[PartnerEngagement | None, Any]:
    """The engagement the client came under, and when they were registered."""
    if file.lead_id is not None:
        registration = await session.scalar(
            select(PartnerClientRegistration)
            .where(
                PartnerClientRegistration.partner_id == file.partner_id,
                or_(
                    PartnerClientRegistration.lead_id == file.lead_id,
                    PartnerClientRegistration.matched_lead_id == file.lead_id,
                ),
            )
            .order_by(
                (PartnerClientRegistration.program_id == file.program_id).desc(),
                PartnerClientRegistration.registered_at,
            )
            .limit(1)
        )
        if registration is not None:
            engagement = await session.get(PartnerEngagement, registration.engagement_id)
            return engagement, registration.registered_at
    engagement = await session.scalar(
        select(PartnerEngagement)
        .join(
            PartnerEngagementProgram,
            PartnerEngagementProgram.engagement_id == PartnerEngagement.id,
        )
        .where(
            PartnerEngagement.partner_id == file.partner_id,
            PartnerEngagementProgram.program_id == file.program_id,
        )
        .order_by(
            (PartnerEngagement.status == "active").desc(),
            (PartnerEngagement.engagement_type == "b2b_collaborator").desc(),
            PartnerEngagement.created_at,
        )
        .limit(1)
    )
    return engagement, file.opened_at


async def terms_of(session: AsyncSession, file: ProcessingFile) -> Terms | None:
    """The Annex 1 commission rate for the file's programme (None = the file has no partner)."""
    if file.partner_id is None:
        return None
    partner = await session.get(Partner, file.partner_id)
    terms = Terms(
        partner_id=file.partner_id,
        partner_name=(partner.legal_name or partner.code) if partner else "Partner",
    )
    engagement, since = await _engagement_for(session, file)
    if engagement is None:
        terms.problem = f"The partner has no agreement covering {file.program.name}."
        return terms
    terms.engagement_type = engagement.engagement_type
    agreement = await session.scalar(
        select(PartnerAgreement)
        .where(PartnerAgreement.engagement_id == engagement.id)
        .order_by((PartnerAgreement.status == "active").desc(), PartnerAgreement.version.desc())
        .limit(1)
    )
    if agreement is None:
        terms.problem = "The partner's agreement isn't signed yet."
        return terms
    terms.agreement_reference = agreement.reference
    annexes = [
        a
        for a in (
            await session.scalars(
                select(AgreementAnnex)
                .where(
                    AgreementAnnex.agreement_id == agreement.id,
                    AgreementAnnex.status.in_(("active", "superseded")),
                    AgreementAnnex.effective_from.is_not(None),
                )
                .order_by(AgreementAnnex.effective_from)
            )
        ).all()
    ]
    if not annexes:
        terms.problem = "The partner's Annex 1 isn't in force yet."
        return terms
    earlier = [a for a in annexes if a.effective_from is not None and a.effective_from <= since]
    annex = earlier[-1] if earlier else annexes[0]
    terms.annex = annex
    row = await session.scalar(
        select(AgreementCommission).where(
            AgreementCommission.annex_id == annex.id,
            AgreementCommission.program_id == file.program_id,
        )
    )
    if row is None or row.rate_type is None:
        terms.problem = f"Annex 1 (version {annex.version}) has no rate for {file.program.name}."
    elif row.rate_type == "none":
        terms.problem = f"No commission on {file.program.name} (Annex 1, version {annex.version})."
    elif row.rate_type == "tba":
        terms.problem = (
            f"Commission on {file.program.name} is to be agreed (Annex 1, version {annex.version})."
        )
    else:
        terms.rate_type = row.rate_type
        terms.rate_value = Decimal(row.rate_value or 0)
        terms.currency = row.currency
    return terms


# --- Keeping commission in step with the payments --------------------------------------------


async def _rows(session: AsyncSession, file_id: uuid.UUID) -> list[FileCommission]:
    return list(
        (
            await session.scalars(
                select(FileCommission)
                .where(FileCommission.file_id == file_id)
                .order_by(FileCommission.due_on, FileCommission.created_at)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


def _base(payment: FilePayment) -> Decimal:
    return Decimal(payment.amount)


def _fixed_share(
    terms: Terms,
    payment: FilePayment,
    charges: list[FilePayment],
    earned_so_far: Decimal,
    rates: Rates,
) -> Decimal:
    """This payment's share of a fixed commission (positive; the caller signs it)."""
    fixed = Decimal(terms.rate_value or 0)
    same = {c.currency for c in charges} | {payment.currency}

    def value(p: FilePayment) -> Decimal | None:
        if len(same) == 1:
            return _base(p)
        return rates.to_aed(p.amount, p.currency, None)

    parts = [value(c) for c in charges]
    total = sum((v for v in parts if v is not None), ZERO)
    mine = value(payment)
    if mine is None or total <= 0:
        return ZERO
    if payment.kind == "refund":
        return min(earned_so_far, (fixed * mine / total).quantize(CENT))
    left = max(fixed - earned_so_far, ZERO)
    if not [c for c in charges if c.status == "due"]:
        last_paid = max(
            (c for c in charges if c.status == "paid"),
            key=lambda c: (c.paid_on or date.min, c.created_at),
            default=None,
        )
        if last_paid is not None and last_paid.id == payment.id:
            return left  # the last TEG fee payment takes what rounding left over
    return min(left, (fixed * mine / total).quantize(CENT))


async def sync(session: AsyncSession, file: ProcessingFile, actor_id: uuid.UUID | None) -> None:
    """Bring the file's commission in step with its TEG fee payments (idempotent)."""
    rows = await _rows(session, file.id)
    payments = await _payments(session, file.id)
    live = {
        p.id: p
        for p in payments
        if p.type == "teg_fee" and p.status == "paid" and p.deleted_at is None
    }
    changed = False
    for row in rows:
        if row.status == "reversed":
            continue
        if row.payment_id in live and row.partner_id == file.partner_id:
            continue
        if row.status == "accrued":
            await session.delete(row)
            changed = True
        elif row.status == "approved":
            row.status = "reversed"
            row.reversed_reason = UNDONE
            row.reversed_by_user_id, row.reversed_at = actor_id, now_utc()
            changed = True
    if changed:
        await session.flush()
    kept = [
        r
        for r in rows
        if r.status == "paid"
        or (_open(r) and r.payment_id in live and r.partner_id == file.partner_id)
    ]
    # Finance reversing commission by hand settles that payment for good.
    have = {r.payment_id for r in kept} | {
        r.payment_id for r in rows if r.status == "reversed" and r.reversed_reason != UNDONE
    }
    terms = await terms_of(session, file)
    if terms is None or not terms.earns:
        return
    charges = [
        p for p in payments if p.kind == "charge" and p.type == "teg_fee" and p.status != "waived"
    ]
    rates = await load_rates(session) if terms.rate_type == "fixed" else Rates([])
    earned = sum(
        (Decimal(r.amount) for r in kept if r.partner_id == file.partner_id),
        ZERO,
    )
    for payment in sorted(live.values(), key=lambda p: (p.paid_on or date.min, p.created_at)):
        if payment.id in have:
            continue
        if terms.rate_type == "percent":
            amount = (_base(payment) * Decimal(terms.rate_value or 0) / 100).quantize(CENT)
            currency = payment.currency
            if payment.kind == "refund":
                amount = min(amount, max(earned, ZERO))
        else:
            amount = _fixed_share(terms, payment, charges, max(earned, ZERO), rates)
            currency = terms.currency or payment.currency
        if amount <= 0:
            continue
        refund = payment.kind == "refund"
        paid_on = payment.paid_on or today()
        session.add(
            FileCommission(
                organization_id=file.organization_id,
                file_id=file.id,
                partner_id=terms.partner_id,
                payment_id=payment.id,
                annex_id=terms.annex.id if terms.annex else None,
                kind="clawback" if refund else "earned",
                rate_type=terms.rate_type,
                rate_value=terms.rate_value,
                amount=-amount if refund else amount,
                currency=currency,
                due_on=paid_on if refund else add_business_days(paid_on, PAYOUT_BUSINESS_DAYS),
                status="accrued",
            )
        )
        earned += -amount if refund else amount
    await session.flush()


# --- Showing it -----------------------------------------------------------------------------


async def _people(session: AsyncSession, rows: list[FileCommission]) -> dict[uuid.UUID, User]:
    ids = {
        i
        for r in rows
        for i in (r.approved_by_user_id, r.paid_by_user_id, r.reversed_by_user_id)
        if i is not None
    }
    if not ids:
        return {}
    return {u.id: u for u in (await session.scalars(select(User).where(User.id.in_(ids)))).all()}


async def _payments_of(
    session: AsyncSession, rows: list[FileCommission]
) -> dict[uuid.UUID, FilePayment]:
    ids = {r.payment_id for r in rows}
    if not ids:
        return {}
    return {
        p.id: p
        for p in (await session.scalars(select(FilePayment).where(FilePayment.id.in_(ids)))).all()
    }


def _open(row: FileCommission) -> bool:
    return row.status in ("accrued", "approved")


def _aed(row: FileCommission, rates: Rates) -> Decimal | None:
    return rates.to_aed(row.amount, row.currency, row.paid_on)


def commission_out(
    row: FileCommission,
    payments: dict[uuid.UUID, FilePayment],
    users: dict[uuid.UUID, User],
    rates: Rates,
    day: date,
) -> CommissionOut:
    """A commission row as the API shows it."""

    def ref(user_id: uuid.UUID | None) -> UserRef | None:
        user = users.get(user_id) if user_id else None
        return UserRef.model_validate(user) if user else None

    payment = payments.get(row.payment_id)
    return CommissionOut(
        id=row.id,
        kind=row.kind,  # type: ignore[arg-type]
        payment_id=row.payment_id,
        payment_label=payment.label if payment else "Payment",
        payment_kept=bool(payment and payment.deleted_at is None and payment.status == "paid"),
        rate_type=row.rate_type,  # type: ignore[arg-type]
        rate_value=Decimal(row.rate_value),
        amount=Decimal(row.amount),
        currency=row.currency,  # type: ignore[arg-type]
        amount_aed=_aed(row, rates),
        due_on=row.due_on,
        status=row.status,  # type: ignore[arg-type]
        overdue=_open(row) and row.due_on < day,
        approved_by=ref(row.approved_by_user_id),
        approved_at=row.approved_at,
        paid_on=row.paid_on,
        method=row.method,  # type: ignore[arg-type]
        reference=row.reference,
        notes=row.notes,
        paid_by=ref(row.paid_by_user_id),
        reversed_reason=row.reversed_reason,
        reversed_by=ref(row.reversed_by_user_id),
        reversed_at=row.reversed_at,
        created_at=row.created_at,
    )


@dataclass
class CommissionSums:
    """Commission on a file in AED (for the file totals)."""

    due: Decimal = ZERO
    paid: Decimal = ZERO
    missing: set[str] | None = None


async def sums_of(session: AsyncSession, file_id: uuid.UUID, rates: Rates) -> CommissionSums:
    """Commission not yet paid and paid, in AED."""
    out = CommissionSums(missing=set())
    for row in await _rows(session, file_id):
        if row.status == "reversed":
            continue
        aed = _aed(row, rates)
        if aed is None:
            out.missing.add(row.currency)  # type: ignore[union-attr]
            continue
        if row.status == "paid":
            out.paid += aed
        else:
            out.due += aed
    return out


async def file_commission(
    session: AsyncSession, file: ProcessingFile, rates: Rates, day: date
) -> FileCommissionOut | None:
    """The partner commission section of the Payments tab (None = no partner)."""
    terms = await terms_of(session, file)
    rows = await _rows(session, file.id)
    if terms is None and not rows:
        return None
    if terms is None:  # the partner was taken off the file after commission was earned
        terms = Terms(
            partner_id=rows[0].partner_id,
            partner_name="Partner",
            problem="The file no longer has a partner.",
        )
    payments = await _payments_of(session, rows)
    users = await _people(session, rows)
    items = [commission_out(r, payments, users, rates, day) for r in rows]
    live = [i for i in items if i.status != "reversed" and i.amount_aed is not None]
    return FileCommissionOut(
        terms=terms.out(),
        items=items,
        due_aed=sum((i.amount_aed or ZERO for i in live if i.status != "paid"), ZERO),
        paid_aed=sum((i.amount_aed or ZERO for i in live if i.status == "paid"), ZERO),
    )


def sign_off_blockers(rows_open: int) -> list[str]:
    """Commission still to approve or pay holds the sign-off back."""
    if not rows_open:
        return []
    return [f"{rows_open} partner commission payment{'s' if rows_open != 1 else ''} not settled."]


async def open_count(session: AsyncSession, file_id: uuid.UUID) -> int:
    """Commission rows still to approve or pay on a file."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(FileCommission)
            .where(
                FileCommission.file_id == file_id,
                FileCommission.status.in_(("accrued", "approved")),
            )
        )
        or 0
    )


# --- Finance actions --------------------------------------------------------------------------


async def _commission(
    session: AsyncSession, current: CurrentUser, commission_id: uuid.UUID
) -> tuple[FileCommission, ProcessingFile]:
    _require(allowed(current).approve, "Only Finance can settle partner commission.")
    row = await session.get(FileCommission, commission_id, populate_existing=True)
    if row is None or row.organization_id != current.organization_id:
        raise not_found("Commission")
    file = await get_file(session, current, row.file_id)
    _not_signed_off(file)
    return row, file


def _what(row: FileCommission) -> str:
    return "clawback" if row.kind == "clawback" else "commission"


async def _label(session: AsyncSession, row: FileCommission) -> str:
    payment = await session.get(FilePayment, row.payment_id)
    return payment.label if payment else "Payment"


async def _after(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file: ProcessingFile,
    row: FileCommission,
    action: str,
    **extra: Any,
) -> FileMoneyOut:
    label = await _label(session, row)
    session.add(_activity(file, current, action, meta={"payment": label, "kind": row.kind}))
    _audit(
        session,
        request,
        current,
        file,
        action,
        {"payment": label, "amount": money_text(Decimal(row.amount), row.currency), **extra},
    )
    await session.commit()
    return await money_of(session, current, file)


async def approve(
    session: AsyncSession, request: Request, current: CurrentUser, commission_id: uuid.UUID
) -> FileMoneyOut:
    """Finance confirms the commission (accrued -> approved)."""
    row, file = await _commission(session, current, commission_id)
    if row.status != "accrued":
        raise invalid("not_accrued", "Only commission waiting for approval can be approved.")
    row.status = "approved"
    row.approved_by_user_id, row.approved_at = current.user.id, now_utc()
    return await _after(session, request, current, file, row, "commission_approved")


async def _tell_partner(session: AsyncSession, file: ProcessingFile, row: FileCommission) -> None:
    """Email the partner that their commission was paid."""
    from app.services import partner_tracking_service  # noqa: PLC0415 - keeps imports light

    if file.lead_id is None or row.kind != "earned":
        return
    lead = await session.get(Lead, file.lead_id)
    if lead is None or lead.partner_id != row.partner_id:
        return
    text = money_text(Decimal(row.amount), row.currency)
    lines = [f"TEG has paid your commission of {text} for {file.client_name}."]
    if row.reference:
        lines.append(f"Payment reference: {row.reference}.")
    lines.append("You can see all your commission in the Partner Portal, under Commissions.")
    await partner_tracking_service._notify(  # noqa: SLF001
        session, lead, "Commission paid", lines, always=True
    )


async def mark_paid(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    commission_id: uuid.UUID,
    body: CommissionPaidIn,
) -> FileMoneyOut:
    """Commission paid to the partner, or a clawback recovered from them (approved -> paid)."""
    row, file = await _commission(session, current, commission_id)
    if row.status != "approved":
        raise invalid("not_approved", "Approve the commission before recording it as paid.")
    if body.paid_on > today():
        raise invalid("future_date", "The payment date can't be in the future.")
    row.status, row.paid_on, row.method = "paid", body.paid_on, body.method
    row.reference = (body.reference or "").strip() or None
    if body.notes is not None:
        row.notes = body.notes.strip() or None
    row.paid_by_user_id = current.user.id
    await _tell_partner(session, file, row)
    return await _after(
        session,
        request,
        current,
        file,
        row,
        "commission_paid",
        paid_on=body.paid_on.isoformat(),
        method=body.method,
        reference=row.reference,
    )


async def unmark_paid(
    session: AsyncSession, request: Request, current: CurrentUser, commission_id: uuid.UUID
) -> FileMoneyOut:
    """Undo a payment to the partner recorded by mistake (paid -> approved)."""
    row, file = await _commission(session, current, commission_id)
    if row.status != "paid":
        raise invalid("not_paid", "This commission isn't recorded as paid.")
    was = row.paid_on
    row.status = "approved"
    row.paid_on = row.method = row.reference = None
    row.paid_by_user_id = None
    await sync(session, file, current.user.id)  # its payment may have been undone meanwhile
    return await _after(
        session,
        request,
        current,
        file,
        row,
        "commission_unpaid",
        paid_on=was.isoformat() if was else None,
    )


async def reverse(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    commission_id: uuid.UUID,
    reason: str,
) -> FileMoneyOut:
    """Cancel commission that won't be paid (with a reason; clause 6h penalties, mistakes)."""
    row, file = await _commission(session, current, commission_id)
    if not _open(row):
        raise invalid("settled", "Only commission not yet paid can be reversed.")
    row.status, row.reversed_reason = "reversed", reason.strip()
    row.reversed_by_user_id, row.reversed_at = current.user.id, now_utc()
    return await _after(
        session, request, current, file, row, "commission_reversed", reason=row.reversed_reason
    )


async def recalculate(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID
) -> FileMoneyOut:
    """Work the file's commission out again (after an Annex 1 or partner change)."""
    _require(allowed(current).approve, "Only Finance can recalculate partner commission.")
    file = await get_file(session, current, file_id)
    _not_signed_off(file)
    before = {(r.payment_id, r.status, r.amount) for r in await _rows(session, file.id)}
    await sync(session, file, current.user.id)
    after = {(r.payment_id, r.status, r.amount) for r in await _rows(session, file.id)}
    if before != after:
        session.add(_activity(file, current, "commission_recalculated"))
        _audit(session, request, current, file, "commission_recalculated", {})
    await session.commit()
    return await money_of(session, current, file)


# --- Payments page ----------------------------------------------------------------------------


def _view_filter(view: CommissionView, day: date) -> list[Any]:
    if view == "paid":
        return [
            FileCommission.status == "paid",
            FileCommission.paid_on >= day - timedelta(PAID_DAYS),
        ]
    return [FileCommission.status == view]


async def queue(
    session: AsyncSession, current: CurrentUser, view: CommissionView
) -> CommissionQueue:
    """Partner commission across the files the caller can open."""
    _require(allowed(current).amounts, "You can't see payments.")
    day = today()
    counts: dict[str, int] = {}
    for name in ("accrued", "approved", "paid"):
        counted = await _scoped(
            session,
            current,
            select(func.count())
            .select_from(FileCommission)
            .join(ProcessingFile, ProcessingFile.id == FileCommission.file_id)
            .where(*_view_filter(name, day)),  # type: ignore[arg-type]
        )
        counts[name] = int(await session.scalar(counted) or 0)
    order = (
        [FileCommission.paid_on.desc()]
        if view == "paid"
        else [FileCommission.due_on, FileCommission.created_at]
    )
    query = await _scoped(
        session,
        current,
        select(FileCommission, ProcessingFile, Partner)
        .join(ProcessingFile, ProcessingFile.id == FileCommission.file_id)
        .join(Partner, Partner.id == FileCommission.partner_id)
        .where(*_view_filter(view, day)),
    )
    rows = (await session.execute(query.order_by(*order).limit(QUEUE_LIMIT))).unique().all()
    commissions = [c for c, _, _ in rows]
    payments = await _payments_of(session, commissions)
    users = await _people(session, commissions)
    rates = await load_rates(session)
    total = ZERO
    items: list[CommissionQueueItem] = []
    for row, file, partner in rows:
        out = commission_out(row, payments, users, rates, day)
        if out.amount_aed is not None:
            total += out.amount_aed
        items.append(
            CommissionQueueItem(
                commission=out,
                file=QueueFile(
                    id=file.id,
                    file_number=file.file_number,
                    client_name=file.client_name,
                    program=file.program.name,
                    case_manager=file.case_manager.full_name if file.case_manager else None,
                ),
                partner=NamedRef(id=partner.id, name=partner.legal_name or partner.code),
            )
        )
    return CommissionQueue(view=view, items=items, counts=counts, total_aed=total)


# --- Partner Portal ---------------------------------------------------------------------------


async def partner_earnings(session: AsyncSession, partner_id: uuid.UUID) -> PartnerEarnings:
    """Commission on the partner's clients (reversed rows are left out)."""
    rows = (
        (
            await session.execute(
                select(FileCommission, ProcessingFile)
                .join(ProcessingFile, ProcessingFile.id == FileCommission.file_id)
                .where(
                    FileCommission.partner_id == partner_id,
                    FileCommission.status != "reversed",
                )
                .order_by(FileCommission.due_on.desc(), FileCommission.created_at.desc())
                .limit(500)
            )
        )
        .unique()
        .all()
    )
    payments = await _payments_of(session, [c for c, _ in rows])
    items: list[PartnerEarning] = []
    totals: dict[str, dict[str, Decimal]] = {}
    for row, file in rows:
        payment = payments.get(row.payment_id)
        amount = Decimal(row.amount)
        items.append(
            PartnerEarning(
                id=row.id,
                client_name=file.client_name,
                program_name=file.program.name,
                instalment=payment.label if payment else "TEG fee",
                kind=row.kind,  # type: ignore[arg-type]
                rate_text=rate_text(row.rate_type, Decimal(row.rate_value), row.currency),
                amount=amount,
                currency=row.currency,  # type: ignore[arg-type]
                status=row.status,  # type: ignore[arg-type]
                earned_on=payment.paid_on if payment else None,
                due_on=row.due_on,
                paid_on=row.paid_on,
                reference=row.reference if row.status == "paid" else None,
            )
        )
        sums = totals.setdefault(row.currency, {"earned": ZERO, "paid": ZERO, "owed": ZERO})
        sums["earned"] += amount
        sums["paid" if row.status == "paid" else "owed"] += amount
    return PartnerEarnings(
        items=items,
        totals=[
            EarningTotal(currency=c, earned=v["earned"], paid=v["paid"], owed=v["owed"])  # type: ignore[arg-type]
            for c, v in sorted(totals.items())
        ],
    )
