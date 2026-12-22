"""Processing P5: money on processing files (decided 21 Dec 2026).

- **Fee templates** (Settings › Fee Templates, ``settings.fee_templates``): per programme, the
  payments a new file is given, optionally only for one investment route. Each can be due a
  number of days after the file opens, and can be a **payment gate**: needed before the file
  enters a named stage (or any stage after it). The Super Admin fills them in.
- **Payments on a file** (menu ``processing.payments``): V shows amounts (without it a user
  sees only the payment status: Sales on their own deals), C/E add and record payments and
  request refunds, D removes a payment, A approves refunds, overrides payment gates and signs
  the file off. The net to TEG is shown to those with E.
- **Refunds** are money paid back: asked for with a reason, approved or rejected (A), then
  recorded as paid. They count against the totals.
- **Totals** are in AED: paid amounts at the rate on the payment date, unpaid ones at the
  latest rate (``fx_rates``, fetched daily, Finance can set a rate by hand).
- **Partner commission** (``processing_commission``): earned as TEG fee payments are received,
  clawed back on TEG fee refunds; it lowers the net to TEG.
- **Finance sign-off**: when everything is received, refunds and partner commission are
  settled; changing money on a signed-off file needs the sign-off undone first.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import PurePath
from typing import Any

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import forbidden, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.integrations.fx import FOREIGN, FxError, get_fx
from app.models.configuration import Program, ProgramRoute
from app.models.identity import User
from app.models.logs import JobRun
from app.models.processing import (
    FeeTemplateItem,
    FilePayment,
    FxRate,
    ProcessingFile,
    TemplateStage,
)
from app.repositories.audit_repository import add_audit_log, log_document_view
from app.schemas.processing import NamedRef, PaymentGate
from app.schemas.processing_money import (
    DecideIn,
    FeeTemplateOut,
    FeeTemplateSave,
    FeeTemplateSummary,
    FileMoneyOut,
    FxRateIn,
    FxRateOut,
    FxRatesOut,
    MoneyAllowed,
    MoneyTotals,
    PaymentIn,
    PaymentOut,
    PaymentProgress,
    PaymentQueue,
    PaymentUpdate,
    ProofOut,
    ProofUploadStart,
    QueueFile,
    QueueItem,
    QueueView,
    RecordPaymentIn,
    RefundIn,
)
from app.schemas.users import UserRef
from app.services import partner_email, partner_service
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_service import (
    HEAD_OFFICE_TZ,
    _activity,
    _scoped,
    get_file,
    not_archived,
)
from app.services.stage_template_service import _program, _ref, current_template

PAY = "processing.payments"
TEMPLATES = "settings.fee_templates"
RATES = "settings.exchange_rates"
TYPE_LABEL = {
    "teg_fee": "TEG professional fee",
    "government_fee": "Government fee",
    "due_diligence_fee": "Due-diligence fee",
    "investment": "Investment / donation",
    "escrow": "Escrow",
    "third_party": "Third-party costs",
}
GOVERNMENT = ("government_fee", "due_diligence_fee", "third_party")
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_PROOF_MB = 25
PROOF_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
PART_BYTES = 3 * 1024 * 1024
QUEUE_LIMIT = 200


def today() -> date:
    """Today in Dubai (the head office)."""
    return now_utc().astimezone(HEAD_OFFICE_TZ).date()


def money_text(amount: Decimal, currency: str) -> str:
    """``USD 1,250.00``."""
    return f"{currency} {amount:,.2f}"


# --- Exchange rates ------------------------------------------------------------------------------


class Rates:
    """Exchange rates to AED, loaded once; a day with no rate uses the nearest earlier one."""

    def __init__(self, rows: list[FxRate]) -> None:
        """Index the rows by currency, oldest first."""
        self._by: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
        for row in sorted(rows, key=lambda r: r.day):
            self._by[row.currency].append((row.day, Decimal(row.aed_per_unit)))

    def rate(self, currency: str, on: date | None) -> Decimal | None:
        """AED per unit on a day (None = the latest); None when there is no rate at all."""
        if currency == "AED":
            return Decimal(1)
        rows = self._by.get(currency)
        if not rows:
            return None
        if on is None:
            return rows[-1][1]
        earlier = [rate for day, rate in rows if day <= on]
        return earlier[-1] if earlier else rows[0][1]

    def to_aed(self, amount: Decimal, currency: str, on: date | None) -> Decimal | None:
        """The amount in AED, or None without a rate."""
        rate = self.rate(currency, on)
        return None if rate is None else (Decimal(amount) * rate).quantize(CENT)


async def load_rates(session: AsyncSession) -> Rates:
    """Every stored rate (a few hundred rows a year)."""
    return Rates(list((await session.scalars(select(FxRate))).all()))


def _rate_out(row: FxRate, users: dict[uuid.UUID, User]) -> FxRateOut:
    user = users.get(row.set_by_user_id) if row.set_by_user_id else None
    return FxRateOut(
        day=row.day,
        currency=row.currency,  # type: ignore[arg-type]
        aed_per_unit=Decimal(row.aed_per_unit),
        source=row.source,  # type: ignore[arg-type]
        set_by=UserRef.model_validate(user) if user else None,
        updated_at=row.updated_at,
    )


async def rates_page(session: AsyncSession) -> FxRatesOut:
    """Settings › Exchange Rates: latest per currency and the last 30 days."""
    since = today() - timedelta(days=30)
    rows = list(
        (await session.scalars(select(FxRate).order_by(FxRate.day.desc(), FxRate.currency))).all()
    )
    user_ids = {r.set_by_user_id for r in rows if r.set_by_user_id}
    users = (
        {u.id: u for u in (await session.scalars(select(User).where(User.id.in_(user_ids)))).all()}
        if user_ids
        else {}
    )
    latest: dict[str, FxRate] = {}
    for row in rows:
        latest.setdefault(row.currency, row)
    run = await session.scalar(
        select(JobRun)
        .where(JobRun.job_name == "fx_rates", JobRun.finished_at.is_not(None))
        .order_by(JobRun.started_at.desc())
        .limit(1)
    )
    return FxRatesOut(
        latest=[_rate_out(latest[c], users) for c in FOREIGN if c in latest],
        recent=[_rate_out(r, users) for r in rows if r.day >= since],
        last_fetch_at=run.finished_at if run else None,
        last_fetch_ok=(run.status == "succeeded") if run else None,
    )


async def set_rate(
    session: AsyncSession, request: Request, current: CurrentUser, body: FxRateIn
) -> FxRatesOut:
    """Finance sets a rate for a day by hand (the daily fetch never overwrites it)."""
    if body.day > today():
        raise invalid("future_rate", "Rates can be set for today or earlier.")
    before = await session.get(FxRate, (body.day, body.currency))
    old = str(before.aed_per_unit) if before else None
    rate = body.aed_per_unit.quantize(Decimal("0.00000001"))
    await session.execute(
        insert(FxRate)
        .values(
            day=body.day,
            currency=body.currency,
            aed_per_unit=rate,
            source="manual",
            set_by_user_id=current.user.id,
        )
        .on_conflict_do_update(
            index_elements=[FxRate.day, FxRate.currency],
            set_={
                "aed_per_unit": rate,
                "source": "manual",
                "set_by_user_id": current.user.id,
                "updated_at": func.now(),
            },
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="fx_rate",
        entity_id=f"{body.day.isoformat()}:{body.currency}",
        action="exchange_rate_set",
        changes={"day": body.day.isoformat(), "currency": body.currency, "rate": [old, str(rate)]},
        request=request,
    )
    await session.commit()
    session.expire_all()
    return await rates_page(session)


async def fetch_rates(session: AsyncSession) -> dict[str, Any]:
    """Fetch today's rates (daily job, or Finance's "Fetch now"); manual rates stay."""
    run = JobRun(organization_id=None, job_name="fx_rates", status="running")
    session.add(run)
    await session.commit()
    day = today()
    try:
        got = await get_fx().latest()
    except FxError as exc:
        run.status, run.error, run.finished_at = "failed", str(exc)[:500], now_utc()
        await session.commit()
        return {"day": day.isoformat(), "error": str(exc)}
    for currency, rate in got.items():
        await session.execute(
            insert(FxRate)
            .values(day=day, currency=currency, aed_per_unit=rate, source="api")
            .on_conflict_do_update(
                index_elements=[FxRate.day, FxRate.currency],
                set_={"aed_per_unit": rate, "updated_at": func.now()},
                where=FxRate.source == "api",
            )
        )
    run.status, run.items_processed, run.finished_at = "succeeded", len(got), now_utc()
    run.meta = {"day": day.isoformat(), "currencies": sorted(got)}
    await session.commit()
    return {"day": day.isoformat(), "rates": len(got)}


# --- Fee templates ----------------------------------------------------------------------------


async def template_summaries(
    session: AsyncSession, current: CurrentUser
) -> list[FeeTemplateSummary]:
    """Every programme with the size of its fee template."""
    programs = (
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id)
            .order_by(Program.is_active.desc(), Program.name)
        )
    ).all()
    sizes = dict(
        (
            await session.execute(
                select(FeeTemplateItem.program_id, func.count())
                .where(
                    FeeTemplateItem.organization_id == current.organization_id,
                    FeeTemplateItem.deleted_at.is_(None),
                )
                .group_by(FeeTemplateItem.program_id)
            )
        ).all()
    )
    return [
        FeeTemplateSummary(program=_ref(p), is_active=p.is_active, item_count=sizes.get(p.id, 0))
        for p in programs
    ]


async def _items(session: AsyncSession, program_id: uuid.UUID) -> list[FeeTemplateItem]:
    return list(
        (
            await session.scalars(
                select(FeeTemplateItem)
                .where(
                    FeeTemplateItem.program_id == program_id, FeeTemplateItem.deleted_at.is_(None)
                )
                .order_by(FeeTemplateItem.position)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


async def _stage_names(session: AsyncSession, program_id: uuid.UUID) -> list[str]:
    template = await current_template(session, program_id)
    return [s.name for s in sorted(template.stages, key=lambda s: s.position)] if template else []


async def fee_template(
    session: AsyncSession, current: CurrentUser, program_id: uuid.UUID
) -> FeeTemplateOut:
    """A programme's fee template (empty until the Super Admin fills it in)."""
    program = await _program(session, current, program_id)
    routes = (
        await session.scalars(
            select(ProgramRoute)
            .where(ProgramRoute.program_id == program.id)
            .order_by(ProgramRoute.is_active.desc(), ProgramRoute.name)
        )
    ).all()
    return FeeTemplateOut(
        program=_ref(program),
        items=[
            {  # type: ignore[misc]
                "id": i.id,
                "route_id": i.route_id,
                "type": i.type,
                "label": i.label,
                "amount": i.amount,
                "currency": i.currency,
                "due_days": i.due_days,
                "before_stage": i.before_stage,
            }
            for i in await _items(session, program.id)
        ],
        routes=[NamedRef(id=r.id, name=r.name) for r in routes],
        stages=await _stage_names(session, program.id),
    )


_FEE_FIELDS = ("route_id", "type", "label", "amount", "currency", "due_days", "before_stage")


def _stage_match(name: str | None, stages: list[str]) -> str | None:
    """The stage's name as written in the list (None when not given)."""
    if not name or not name.strip():
        return None
    wanted = name.strip().casefold()
    return next((s for s in stages if s.casefold() == wanted), None)


async def save_fee_template(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    program_id: uuid.UUID,
    body: FeeTemplateSave,
) -> FeeTemplateOut:
    """Replace a programme's fee template, in order (files already open keep their copy)."""
    program = await _program(session, current, program_id)
    existing = {i.id: i for i in await _items(session, program.id)}
    routes = set(
        (
            await session.scalars(
                select(ProgramRoute.id).where(ProgramRoute.program_id == program.id)
            )
        ).all()
    )
    stages = await _stage_names(session, program.id)
    clean: list[dict[str, Any]] = []
    for item in body.items:
        if item.id is not None and item.id not in existing:
            raise invalid("unknown_item", "The template changed meanwhile. Reload and try again.")
        if item.route_id is not None and item.route_id not in routes:
            raise invalid("unknown_route", f"{item.label}: that route isn't in this programme.")
        gate = _stage_match(item.before_stage, stages)
        if item.before_stage and item.before_stage.strip() and gate is None:
            raise invalid(
                "unknown_stage",
                f"{item.label}: {item.before_stage} isn't one of this programme's stages.",
            )
        values = item.model_dump(include=set(_FEE_FIELDS))
        values["label"] = item.label.strip()
        values["before_stage"] = gate
        clean.append({"id": item.id, **values})
    before = [
        {k: str(getattr(i, k)) if k == "amount" else getattr(i, k) for k in _FEE_FIELDS}
        for i in existing.values()
    ]
    kept: set[uuid.UUID] = set()
    for position, values in enumerate(clean, start=1):
        item_id = values.pop("id")
        row = existing.get(item_id) if item_id else None
        if row is None:
            session.add(
                FeeTemplateItem(
                    organization_id=current.organization_id,
                    program_id=program.id,
                    position=position,
                    created_by_user_id=current.user.id,
                    **values,
                )
            )
        else:
            kept.add(row.id)
            row.position = position
            for key, value in values.items():
                setattr(row, key, value)
    now = now_utc()
    for row in existing.values():
        if row.id not in kept:
            row.deleted_at = now
    after = [{k: str(v[k]) if k == "amount" else v[k] for k in _FEE_FIELDS} for v in clean]
    if before != after:
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="program",
            entity_id=program.id,
            action="fee_template_saved",
            changes={
                "programme": program.name,
                "payments": [
                    [f"{b['label']} {b['currency']} {b['amount']}" for b in before],
                    [f"{a['label']} {a['currency']} {a['amount']}" for a in after],
                ],
            },
            request=request,
        )
    await session.commit()
    return await fee_template(session, current, program.id)


# --- Rights -------------------------------------------------------------------------------------


def allowed(current: CurrentUser) -> MoneyAllowed:
    """What the caller may do with money (the same on every file they can open)."""
    view = current.can(PAY, "view")
    return MoneyAllowed(
        amounts=view,
        edit=view and current.can(PAY, "edit"),
        delete=view and current.can(PAY, "delete"),
        approve=view and current.can(PAY, "assign"),
    )


def can_override_payments(current: CurrentUser) -> bool:
    """Override a payment gate (Finance and up)."""
    return current.can(PAY, "assign")


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise forbidden(message)


def _not_signed_off(file: ProcessingFile) -> None:
    if file.finance_signed_off_at is not None:
        raise invalid(
            "signed_off", "Finance signed this file off. Undo the sign-off to change its payments."
        )


# --- Payments on a file -----------------------------------------------------------------------


async def _payments(session: AsyncSession, file_id: uuid.UUID) -> list[FilePayment]:
    return list(
        (
            await session.scalars(
                select(FilePayment)
                .where(FilePayment.file_id == file_id, FilePayment.deleted_at.is_(None))
                .order_by(
                    FilePayment.kind,
                    FilePayment.due_on.is_(None),
                    FilePayment.due_on,
                    FilePayment.created_at,
                )
                .execution_options(populate_existing=True)
            )
        ).all()
    )


def _is_overdue(payment: FilePayment, day: date) -> bool:
    return (
        payment.kind == "charge"
        and payment.status == "due"
        and payment.due_on is not None
        and payment.due_on < day
    )


def payment_out(
    payment: FilePayment, rates: Rates, users: dict[uuid.UUID, User], day: date
) -> PaymentOut:
    """A payment as the API shows it."""

    def ref(user_id: uuid.UUID | None) -> UserRef | None:
        user = users.get(user_id) if user_id else None
        return UserRef.model_validate(user) if user else None

    return PaymentOut(
        id=payment.id,
        kind=payment.kind,  # type: ignore[arg-type]
        type=payment.type,  # type: ignore[arg-type]
        label=payment.label,
        amount=Decimal(payment.amount),
        currency=payment.currency,  # type: ignore[arg-type]
        amount_aed=rates.to_aed(payment.amount, payment.currency, payment.paid_on),
        due_on=payment.due_on,
        before_stage=payment.before_stage,
        status=payment.status,  # type: ignore[arg-type]
        overdue=_is_overdue(payment, day),
        paid_on=payment.paid_on,
        method=payment.method,  # type: ignore[arg-type]
        reference=payment.reference,
        notes=payment.notes,
        refund_of_id=payment.refund_of_id,
        reason=payment.reason,
        decided_by=ref(payment.decided_by_user_id),
        decided_at=payment.decided_at,
        decision_note=payment.decision_note,
        proof=ProofOut(
            file_name=payment.proof_file_name or "proof",
            mime_type=payment.proof_mime_type or "application/octet-stream",
            size_bytes=int(payment.proof_size_bytes or 0),
        )
        if payment.proof_status == "active"
        else None,
        recorded_by=ref(payment.recorded_by_user_id),
        from_template=payment.template_item_id is not None,
        created_at=payment.created_at,
    )


def progress(payments: list[FilePayment], day: date) -> PaymentProgress:
    """Payment status without amounts."""
    charges = [p for p in payments if p.kind == "charge" and p.status != "waived"]
    due = [p for p in charges if p.status == "due"]
    dates = sorted(p.due_on for p in due if p.due_on is not None)
    return PaymentProgress(
        total=len(charges),
        paid=sum(1 for p in charges if p.status == "paid"),
        due=len(due),
        overdue=sum(1 for p in due if _is_overdue(p, day)),
        next_due_on=dates[0] if dates else None,
        refunds_pending=sum(
            1 for p in payments if p.kind == "refund" and p.status in ("requested", "approved")
        ),
    )


def totals(
    payments: list[FilePayment],
    rates: Rates,
    day: date,
    with_net: bool,
    commission_due: Decimal = ZERO,
    commission_paid: Decimal = ZERO,
) -> MoneyTotals:
    """File totals in AED (rules in the module docstring)."""
    sums = defaultdict(lambda: ZERO)
    missing: set[str] = set()
    for p in payments:
        if p.kind == "charge" and p.status == "waived":
            continue
        if p.kind == "refund" and p.status != "paid":
            continue
        aed = rates.to_aed(p.amount, p.currency, p.paid_on)
        if aed is None:
            missing.add(p.currency)
            continue
        if p.kind == "refund":
            sums["refunded"] += aed
            if p.type == "teg_fee":
                sums["teg"] -= aed
            continue
        sums["contracted"] += aed
        if p.status == "paid":
            sums["received"] += aed
            if p.type in GOVERNMENT:
                sums["government"] += aed
            if p.type == "teg_fee":
                sums["teg"] += aed
        else:
            sums["outstanding"] += aed
            if _is_overdue(p, day):
                sums["overdue"] += aed
    return MoneyTotals(
        contracted=sums["contracted"],
        received=sums["received"],
        outstanding=sums["outstanding"],
        overdue=sums["overdue"],
        refunded=sums["refunded"],
        government_paid=sums["government"],
        commission_due=commission_due,
        commission_paid=commission_paid,
        net_to_teg=sums["teg"] - commission_due - commission_paid if with_net else None,
        missing_rates=sorted(missing),
    )


def sign_off_blockers(payments: list[FilePayment], commission_open: int = 0) -> list[str]:
    """Why the file can't be signed off yet (empty = it can)."""
    problems: list[str] = []
    if not [p for p in payments if p.kind == "charge" and p.status != "waived"]:
        problems.append("No payments are recorded on this file.")
    due = [p for p in payments if p.kind == "charge" and p.status == "due"]
    if due:
        problems.append(f"{len(due)} payment{'s' if len(due) != 1 else ''} not received yet.")
    refunds = [p for p in payments if p.kind == "refund" and p.status in ("requested", "approved")]
    if refunds:
        problems.append(f"{len(refunds)} refund{'s' if len(refunds) != 1 else ''} not settled yet.")
    if commission_open:
        plural = "s" if commission_open != 1 else ""
        problems.append(f"{commission_open} partner commission payment{plural} not settled yet.")
    return problems


async def _users(session: AsyncSession, payments: list[FilePayment]) -> dict[uuid.UUID, User]:
    ids = {
        i for p in payments for i in (p.decided_by_user_id, p.recorded_by_user_id) if i is not None
    }
    if not ids:
        return {}
    return {u.id: u for u in (await session.scalars(select(User).where(User.id.in_(ids)))).all()}


async def template_items_for(session: AsyncSession, file: ProcessingFile) -> list[FeeTemplateItem]:
    """The fee template payments that apply to the file's programme and route."""
    return [
        i
        for i in await _items(session, file.program_id)
        if i.route_id is None or i.route_id == file.route_id
    ]


async def _available(
    session: AsyncSession, file: ProcessingFile, payments: list[FilePayment]
) -> list[FeeTemplateItem]:
    have = {p.template_item_id for p in payments if p.template_item_id}
    return [i for i in await template_items_for(session, file) if i.id not in have]


async def money_of(
    session: AsyncSession, current: CurrentUser, file: ProcessingFile
) -> FileMoneyOut:
    """The Payments tab."""
    rights = allowed(current)
    payments = await _payments(session, file.id)
    day = today()
    signer = (
        await session.get(User, file.finance_signed_off_by_user_id)
        if file.finance_signed_off_by_user_id
        else None
    )
    names = [s.name for s in sorted(file.template.stages, key=lambda s: s.position)]
    if not rights.amounts:
        return FileMoneyOut(
            file_id=file.id,
            allowed=rights,
            progress=progress(payments, day),
            totals=None,
            payments=[],
            stages=names,
            template_items_available=0,
            signed_off_at=file.finance_signed_off_at,
            signed_off_by=UserRef.model_validate(signer) if signer else None,
            sign_off_blockers=[],
            commission=None,
        )
    from app.services import processing_commission  # noqa: PLC0415 - it imports this module

    rates = await load_rates(session)
    users = await _users(session, payments)
    commission = await processing_commission.file_commission(session, file, rates, day)
    open_commission = await processing_commission.open_count(session, file.id)
    return FileMoneyOut(
        file_id=file.id,
        allowed=rights,
        progress=progress(payments, day),
        totals=totals(
            payments,
            rates,
            day,
            rights.edit,
            commission.due_aed if commission else ZERO,
            commission.paid_aed if commission else ZERO,
        ),
        payments=[payment_out(p, rates, users, day) for p in payments],
        stages=names,
        template_items_available=len(await _available(session, file, payments)),
        signed_off_at=file.finance_signed_off_at,
        signed_off_by=UserRef.model_validate(signer) if signer else None,
        sign_off_blockers=sign_off_blockers(payments, open_commission),
        commission=commission,
    )


async def file_money(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID
) -> FileMoneyOut:
    """The Payments tab of a file the caller can open."""
    return await money_of(session, current, await get_file(session, current, file_id))


def _audit(
    session: AsyncSession,
    request: Request | None,
    current: CurrentUser,
    file: ProcessingFile,
    action: str,
    changes: dict[str, Any],
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action=action,
        changes={"file_number": file.file_number, **changes},
        request=request,
    )


async def _sync_commission(
    session: AsyncSession, file: ProcessingFile, current: CurrentUser
) -> None:
    """Partner commission follows the TEG fee payments."""
    from app.services import processing_commission  # noqa: PLC0415 - it imports this module

    await session.flush()
    await processing_commission.sync(session, file, current.user.id)


async def _refresh_alerts(session: AsyncSession, file: ProcessingFile) -> None:
    """Re-check the file's payment alerts at once (raise or withdraw them)."""
    from app.services import processing_alerts  # noqa: PLC0415 - it imports this module

    await processing_alerts.refresh_file(session, file)


def _log(
    session: AsyncSession,
    file: ProcessingFile,
    current: CurrentUser,
    type_: str,
    payment: FilePayment,
    **extra: Any,
) -> None:
    """Timeline entry (no amounts: the timeline is open to everyone on the file)."""
    session.add(
        _activity(
            file,
            current,
            type_,
            meta={"payment": payment.label, "kind": payment.kind, **extra},
        )
    )


def _new_from_template(
    file: ProcessingFile, item: FeeTemplateItem, user_id: uuid.UUID | None, opened: date
) -> FilePayment:
    return FilePayment(
        organization_id=file.organization_id,
        file_id=file.id,
        template_item_id=item.id,
        kind="charge",
        type=item.type,
        label=item.label,
        amount=item.amount,
        currency=item.currency,
        due_on=opened + timedelta(days=item.due_days) if item.due_days is not None else None,
        before_stage=item.before_stage,
        status="due",
        created_by_user_id=user_id,
    )


async def schedule_new_file(
    session: AsyncSession, file: ProcessingFile, user_id: uuid.UUID | None
) -> int:
    """A file just opened gets its fee template (called by the file-opening code)."""
    opened = file.opened_at.astimezone(HEAD_OFFICE_TZ).date()
    items = await template_items_for(session, file)
    for item in items:
        session.add(_new_from_template(file, item, user_id, opened))
    return len(items)


async def apply_template(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID
) -> FileMoneyOut:
    """Add the fee template payments the file doesn't have yet."""
    _require(allowed(current).edit, "You can't change payments.")
    file = await get_file(session, current, file_id)
    _not_signed_off(file)
    missing = await _available(session, file, await _payments(session, file.id))
    if not missing:
        raise invalid("nothing_to_add", "This file already has every fee template payment.")
    opened = file.opened_at.astimezone(HEAD_OFFICE_TZ).date()
    for item in missing:
        session.add(_new_from_template(file, item, current.user.id, opened))
    session.add(
        _activity(
            file, current, "fee_template_applied", meta={"payments": [i.label for i in missing]}
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "fee_template_applied",
        {"payments": [i.label for i in missing]},
    )
    await session.commit()
    return await money_of(session, current, file)


def _gate_name(file: ProcessingFile, name: str | None) -> str | None:
    if not name or not name.strip():
        return None
    match = _stage_match(name, [s.name for s in file.template.stages])
    if match is None:
        raise invalid("unknown_stage", f"{name} isn't one of this file's stages.")
    return match


async def _payment(
    session: AsyncSession, current: CurrentUser, payment_id: uuid.UUID
) -> tuple[FilePayment, ProcessingFile]:
    payment = await session.get(FilePayment, payment_id, populate_existing=True)
    if payment is None or payment.deleted_at is not None:
        raise not_found("Payment")
    file = await get_file(session, current, payment.file_id)
    return payment, file


async def add_payment(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: PaymentIn,
) -> FileMoneyOut:
    """Add a payment to the file's schedule."""
    _require(allowed(current).edit, "You can't change payments.")
    file = await get_file(session, current, file_id)
    _not_signed_off(file)
    payment = FilePayment(
        organization_id=file.organization_id,
        file_id=file.id,
        kind="charge",
        type=body.type,
        label=body.label.strip(),
        amount=body.amount,
        currency=body.currency,
        due_on=body.due_on,
        before_stage=_gate_name(file, body.before_stage),
        status="due",
        notes=(body.notes or "").strip() or None,
        created_by_user_id=current.user.id,
    )
    session.add(payment)
    _log(session, file, current, "payment_added", payment)
    _audit(
        session,
        request,
        current,
        file,
        "payment_added",
        {"payment": payment.label, "amount": money_text(body.amount, body.currency)},
    )
    await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def update_payment(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    body: PaymentUpdate,
) -> FileMoneyOut:
    """Change a payment that isn't settled (a due charge or a refund not yet decided)."""
    _require(allowed(current).edit, "You can't change payments.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.status not in ("due", "requested"):
        raise invalid(
            "settled", "Only payments not yet received (or refunds not yet decided) can be changed."
        )
    changes = body.model_dump(exclude_unset=True)
    if "before_stage" in changes:
        changes["before_stage"] = _gate_name(file, changes["before_stage"])
    for key in ("label", "notes"):
        if key in changes and changes[key] is not None:
            changes[key] = changes[key].strip() or None
    if changes.get("label") is None:
        changes.pop("label", None)
    for key in ("type", "amount", "currency"):
        if key in changes and changes[key] is None:
            changes.pop(key)
    diff: dict[str, list[Any]] = {}
    for key, value in changes.items():
        old = getattr(payment, key)
        if old != value:
            diff[key] = [
                str(old) if old is not None else None,
                str(value) if value is not None else None,
            ]
            setattr(payment, key, value)
    if diff:
        _log(session, file, current, "payment_updated", payment, fields=sorted(diff))
        _audit(
            session, request, current, file, "payment_updated", {"payment": payment.label, **diff}
        )
        await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def record_payment(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    body: RecordPaymentIn,
) -> FileMoneyOut:
    """Money received on a charge, or an approved refund paid out."""
    _require(allowed(current).edit, "You can't record payments.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.kind == "charge" and payment.status != "due":
        raise invalid("not_due", "This payment isn't waiting to be received.")
    if payment.kind == "refund" and payment.status != "approved":
        raise invalid("not_approved", "A refund is paid only after it's approved.")
    if payment.amount <= 0:
        raise invalid("no_amount", "Set the amount before recording the payment.")
    if body.paid_on > today():
        raise invalid("future_date", "The payment date can't be in the future.")
    payment.status, payment.paid_on = "paid", body.paid_on
    payment.method = body.method
    payment.reference = (body.reference or "").strip() or None
    if body.notes is not None:
        payment.notes = body.notes.strip() or None
    payment.recorded_by_user_id = current.user.id
    _log(
        session,
        file,
        current,
        "payment_recorded" if payment.kind == "charge" else "refund_paid",
        payment,
    )
    _audit(
        session,
        request,
        current,
        file,
        "payment_recorded" if payment.kind == "charge" else "refund_paid",
        {
            "payment": payment.label,
            "amount": money_text(payment.amount, payment.currency),
            "paid_on": body.paid_on.isoformat(),
            "method": body.method,
            "reference": payment.reference,
        },
    )
    await _sync_commission(session, file, current)
    await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def unrecord_payment(
    session: AsyncSession, request: Request, current: CurrentUser, payment_id: uuid.UUID
) -> FileMoneyOut:
    """Undo a payment recorded by mistake (back to due / approved)."""
    _require(allowed(current).edit, "You can't change payments.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.status != "paid":
        raise invalid("not_paid", "This payment isn't recorded as paid.")
    was = payment.paid_on
    payment.status = "due" if payment.kind == "charge" else "approved"
    payment.paid_on = payment.method = payment.reference = None
    payment.recorded_by_user_id = None
    _log(session, file, current, "payment_unrecorded", payment)
    _audit(
        session,
        request,
        current,
        file,
        "payment_unrecorded",
        {"payment": payment.label, "paid_on": was.isoformat() if was else None},
    )
    await _sync_commission(session, file, current)
    await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def waive_payment(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    reason: str,
) -> FileMoneyOut:
    """A charge the client won't pay after all (with a reason)."""
    _require(allowed(current).edit, "You can't change payments.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.kind != "charge" or payment.status != "due":
        raise invalid("not_due", "Only a payment not yet received can be waived.")
    payment.status, payment.reason = "waived", reason.strip()
    _log(session, file, current, "payment_waived", payment, reason=payment.reason)
    _audit(
        session,
        request,
        current,
        file,
        "payment_waived",
        {"payment": payment.label, "reason": payment.reason},
    )
    await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def lift_gate(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    reason: str,
) -> FileMoneyOut:
    """Finance lets the file move on before this payment arrives (with a reason)."""
    _require(allowed(current).approve, "Only Finance can lift a payment gate.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.kind != "charge" or payment.status != "due" or not payment.before_stage:
        raise invalid("no_gate", "This payment doesn't hold the file back.")
    stage, payment.before_stage = payment.before_stage, None
    _log(session, file, current, "payment_gate_lifted", payment, stage=stage, reason=reason.strip())
    _audit(
        session,
        request,
        current,
        file,
        "payment_gate_lifted",
        {"payment": payment.label, "stage": stage, "reason": reason.strip()},
    )
    await session.commit()
    return await money_of(session, current, file)


async def request_refund(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: RefundIn,
) -> FileMoneyOut:
    """Ask for a refund; Finance approves it before it is paid."""
    _require(allowed(current).edit, "You can't request refunds.")
    file = await get_file(session, current, file_id)
    _not_signed_off(file)
    if body.refund_of_id is not None:
        original = await session.get(FilePayment, body.refund_of_id)
        if (
            original is None
            or original.file_id != file.id
            or original.kind != "charge"
            or original.status != "paid"
        ):
            raise invalid(
                "refund_of", "Refunds can only be against a payment received on this file."
            )
    payment = FilePayment(
        organization_id=file.organization_id,
        file_id=file.id,
        kind="refund",
        type=body.type,
        label=body.label.strip(),
        amount=body.amount,
        currency=body.currency,
        status="requested",
        refund_of_id=body.refund_of_id,
        reason=body.reason.strip(),
        created_by_user_id=current.user.id,
    )
    session.add(payment)
    _log(session, file, current, "refund_requested", payment, reason=payment.reason)
    _audit(
        session,
        request,
        current,
        file,
        "refund_requested",
        {
            "payment": payment.label,
            "amount": money_text(body.amount, body.currency),
            "reason": payment.reason,
        },
    )
    await session.commit()
    return await money_of(session, current, file)


async def decide_refund(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    body: DecideIn,
) -> FileMoneyOut:
    """Approve or reject a refund (Finance and up)."""
    _require(allowed(current).approve, "Only Finance can approve refunds.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    if payment.kind != "refund" or payment.status != "requested":
        raise invalid("not_requested", "This refund isn't waiting for a decision.")
    note = (body.note or "").strip() or None
    if not body.approve and not note:
        raise invalid("note_required", "Say why the refund is rejected.")
    payment.status = "approved" if body.approve else "rejected"
    payment.decided_by_user_id, payment.decided_at = current.user.id, now_utc()
    payment.decision_note = note
    action = "refund_approved" if body.approve else "refund_rejected"
    _log(session, file, current, action, payment, note=note)
    _audit(
        session,
        request,
        current,
        file,
        action,
        {
            "payment": payment.label,
            "amount": money_text(payment.amount, payment.currency),
            "note": note,
        },
    )
    await session.commit()
    return await money_of(session, current, file)


async def remove_payment(
    session: AsyncSession, request: Request, current: CurrentUser, payment_id: uuid.UUID
) -> FileMoneyOut:
    """Remove a payment added by mistake (Finance and Super Admin)."""
    _require(allowed(current).delete, "You can't remove payments.")
    payment, file = await _payment(session, current, payment_id)
    _not_signed_off(file)
    payment.deleted_at = now_utc()
    _log(session, file, current, "payment_removed", payment)
    _audit(
        session,
        request,
        current,
        file,
        "payment_removed",
        {
            "payment": payment.label,
            "amount": money_text(payment.amount, payment.currency),
            "status": payment.status,
        },
    )
    await _sync_commission(session, file, current)
    await _refresh_alerts(session, file)
    await session.commit()
    return await money_of(session, current, file)


async def sign_off(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    signed: bool,
) -> FileMoneyOut:
    """Finance signs the file's money off (or undoes that)."""
    _require(allowed(current).approve, "Only Finance can sign files off.")
    file = await get_file(session, current, file_id)
    if signed:
        if file.finance_signed_off_at is not None:
            raise invalid("signed_off", "This file is already signed off.")
        from app.services import processing_commission  # noqa: PLC0415 - it imports this module

        blockers = sign_off_blockers(
            await _payments(session, file.id),
            await processing_commission.open_count(session, file.id),
        )
        if blockers:
            raise invalid("cannot_sign_off", " ".join(blockers))
        file.finance_signed_off_at, file.finance_signed_off_by_user_id = now_utc(), current.user.id
        action = "finance_signed_off"
    else:
        if file.finance_signed_off_at is None:
            raise invalid("not_signed_off", "This file isn't signed off.")
        file.finance_signed_off_at = file.finance_signed_off_by_user_id = None
        action = "finance_sign_off_undone"
    session.add(_activity(file, current, action))
    _audit(session, request, current, file, action, {})
    await session.commit()
    return await money_of(session, current, file)


# --- Payment gates -------------------------------------------------------------------------------


async def _waiting(
    session: AsyncSession, file: ProcessingFile, stages: list[TemplateStage]
) -> dict[str, list[str]]:
    """Stage name -> labels of payments it needs that aren't received yet."""
    names = {s.name.casefold(): s.name for s in sorted(stages, key=lambda s: s.position)}
    waiting: dict[str, list[str]] = {}
    if not names:
        return waiting
    for payment in await _payments(session, file.id):
        if (
            payment.kind == "charge"
            and payment.status == "due"
            and payment.before_stage
            and payment.before_stage.casefold() in names
        ):
            waiting.setdefault(names[payment.before_stage.casefold()], []).append(payment.label)
    order = list(names.values())
    return dict(sorted(waiting.items(), key=lambda kv: order.index(kv[0])))


async def gate_problems(
    session: AsyncSession, file: ProcessingFile, stages: list[TemplateStage]
) -> list[str]:
    """Payments needed before the file can enter these stages and aren't received yet."""
    return [
        f"{stage} needs payment first: {', '.join(labels)}."
        for stage, labels in (await _waiting(session, file, stages)).items()
    ]


async def gates_waiting(session: AsyncSession, file: ProcessingFile) -> list[PaymentGate]:
    """Every stage of the file still waiting for payments (for the move dialog)."""
    return [
        PaymentGate(stage=stage, payments=labels)
        for stage, labels in (await _waiting(session, file, list(file.template.stages))).items()
    ]


# --- Proof of payment ---------------------------------------------------------------------------


def _proof_type(file_name: str, mime_type: str) -> str | None:
    suffix = PurePath(file_name).suffix.lower()
    if suffix in PROOF_TYPES:
        return PROOF_TYPES[suffix]
    mime = (mime_type or "").lower()
    return mime if mime in set(PROOF_TYPES.values()) else None


async def _payments_folder(session: AsyncSession, file: ProcessingFile) -> str:
    """``<file folder> / Payments`` (made on the first proof)."""
    from app.services.processing_documents import _folder_for, _folder_name  # noqa: PLC0415

    folder = await _folder_for(session, file, None)
    await session.refresh(file, ["payments_folder_id"])
    if not file.payments_folder_id:
        file.payments_folder_id = await get_drive().create_folder(_folder_name("Payments"), folder)
        await session.commit()
    return str(file.payments_folder_id)


async def start_proof_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    body: ProofUploadStart,
) -> str:
    """Open a Drive upload for a payment's proof; returns the upload URL."""
    _require(allowed(current).edit, "You can't change payments.")
    payment, file = await _payment(session, current, payment_id)
    mime = _proof_type(body.file_name, body.mime_type)
    if mime is None:
        raise invalid("file_type", "Upload a PDF, JPG, PNG or iPhone photo (HEIC).")
    if body.size_bytes > MAX_PROOF_MB * 1024 * 1024:
        raise invalid("file_size", f"Files can be up to {MAX_PROOF_MB} MB.")
    suffix = PurePath(body.file_name).suffix.lower() or ".pdf"
    try:
        folder = await _payments_folder(session, file)
        origin = request.headers.get("origin") or partner_email.web_link("")
        from app.services.processing_documents import _folder_name  # noqa: PLC0415

        name = _folder_name(f"{payment.label} {payment.paid_on or today()}") + suffix
        url = await get_drive().start_upload(name, mime, body.size_bytes, folder, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    payment.proof_status = "pending"
    payment.proof_folder_id = folder
    payment.proof_file_name = body.file_name.strip()[:255] or f"proof{suffix}"
    payment.proof_mime_type = mime
    payment.proof_size_bytes = body.size_bytes
    payment.proof_drive_file_id = None
    await session.commit()
    return url


async def complete_proof_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    payment_id: uuid.UUID,
    drive_file_id: str,
) -> FileMoneyOut:
    """Check what Drive received, then keep it as the payment's proof."""
    _require(allowed(current).edit, "You can't change payments.")
    payment, file = await _payment(session, current, payment_id)
    if payment.proof_status != "pending":
        raise not_found("Upload")
    try:
        stored = await get_drive().get_file(drive_file_id)
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if payment.proof_folder_id not in stored.parents or stored.size != payment.proof_size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    payment.proof_status, payment.proof_drive_file_id = "active", drive_file_id
    _log(session, file, current, "payment_proof_uploaded", payment)
    _audit(
        session,
        request,
        current,
        file,
        "payment_proof_uploaded",
        {"payment": payment.label, "file_name": payment.proof_file_name},
    )
    await session.commit()
    return await money_of(session, current, file)


@dataclass
class Part:
    """One part of a proof download."""

    file_name: str
    mime_type: str
    content: bytes
    parts: int


async def download_proof(
    session: AsyncSession,
    current: CurrentUser,
    payment_id: uuid.UUID,
    part: int,
    request: Request | None = None,
) -> Part:
    """A part of a payment's proof (served through the CRM)."""
    _require(allowed(current).amounts, "You can't see payments.")
    payment, file = await _payment(session, current, payment_id)
    not_archived(file)
    if payment.proof_status != "active" or not payment.proof_drive_file_id:
        raise not_found("Proof of payment")
    size = int(payment.proof_size_bytes or 0)
    parts = max(1, -(-size // PART_BYTES))
    if part < 0 or part >= parts:
        raise invalid("invalid_part", "That part of the file doesn't exist.")
    start = part * PART_BYTES
    end = min(size, start + PART_BYTES) - 1
    try:
        content = (
            await get_drive().download_range(payment.proof_drive_file_id, start, end)
            if end >= start
            else b""
        )
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    if part == 0:
        await log_document_view(
            session,
            request,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            file_id=file.id,
            details={
                "kind": "payment_proof",
                "document": f"Proof of payment: {payment.label}",
                "file_name": payment.proof_file_name,
            },
        )
    return Part(
        payment.proof_file_name or "proof",
        payment.proof_mime_type or "application/octet-stream",
        content,
        parts,
    )


# --- Payments page ----------------------------------------------------------------------------


def _view_filter(view: QueueView, day: date) -> list[Any]:
    if view == "overdue":
        return [FilePayment.kind == "charge", FilePayment.status == "due", FilePayment.due_on < day]
    if view == "upcoming":
        return [
            FilePayment.kind == "charge",
            FilePayment.status == "due",
            or_(FilePayment.due_on.is_(None), FilePayment.due_on >= day),
            or_(FilePayment.due_on.is_(None), FilePayment.due_on <= day + timedelta(days=30)),
        ]
    if view == "refunds":
        return [FilePayment.kind == "refund", FilePayment.status.in_(("requested", "approved"))]
    return [FilePayment.status == "paid", FilePayment.paid_on >= day - timedelta(days=30)]


async def queue(session: AsyncSession, current: CurrentUser, view: QueueView) -> PaymentQueue:
    """Payments across the files the caller can open: overdue, due soon, refunds, received."""
    _require(allowed(current).amounts, "You can't see payments.")
    day = today()
    base = await _scoped(
        session,
        current,
        select(FilePayment, ProcessingFile)
        .join(ProcessingFile, ProcessingFile.id == FilePayment.file_id)
        .where(FilePayment.deleted_at.is_(None)),
    )
    counts: dict[str, int] = {}
    for name in ("overdue", "upcoming", "refunds", "received"):
        counted = await _scoped(
            session,
            current,
            select(func.count())
            .select_from(FilePayment)
            .join(ProcessingFile, ProcessingFile.id == FilePayment.file_id)
            .where(FilePayment.deleted_at.is_(None), *_view_filter(name, day)),  # type: ignore[arg-type]
        )
        counts[name] = int(await session.scalar(counted) or 0)
    order = (
        [FilePayment.paid_on.desc()]
        if view == "received"
        else [FilePayment.due_on.is_(None), FilePayment.due_on, FilePayment.created_at]
    )
    rows = (
        (
            await session.execute(
                base.where(*_view_filter(view, day)).order_by(*order).limit(QUEUE_LIMIT)
            )
        )
        .unique()
        .all()
    )
    payments = [p for p, _ in rows]
    rates = await load_rates(session)
    users = await _users(session, payments)
    total = ZERO
    items: list[QueueItem] = []
    for payment, file in rows:
        out = payment_out(payment, rates, users, day)
        if out.amount_aed is not None:
            total += out.amount_aed
        items.append(
            QueueItem(
                payment=out,
                file=QueueFile(
                    id=file.id,
                    file_number=file.file_number,
                    client_name=file.client_name,
                    program=file.program.name,
                    case_manager=file.case_manager.full_name if file.case_manager else None,
                ),
            )
        )
    return PaymentQueue(view=view, items=items, counts=counts, total_aed=total)


# --- Alerts -------------------------------------------------------------------------------------


async def overdue_charges(
    session: AsyncSession, file_ids: list[uuid.UUID], day: date
) -> list[FilePayment]:
    """Charges on these files that reached their due date unpaid (for processing alerts)."""
    if not file_ids:
        return []
    return list(
        (
            await session.scalars(
                select(FilePayment).where(
                    FilePayment.file_id.in_(file_ids),
                    FilePayment.deleted_at.is_(None),
                    FilePayment.kind == "charge",
                    FilePayment.status == "due",
                    FilePayment.due_on <= day,
                )
            )
        ).all()
    )
