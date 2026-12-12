"""Commission for TEG staff (menu ``staff_commission``). Not connected with B2B commission.

- **Rates:** a standard rate per programme (percentage of the deal value, a fixed amount per
  closed deal, or no commission), and optionally a staff member's own rate for a programme,
  which replaces the standard rate for that person. Only Super Admin changes rates.
- **History:** changing a rate ends the old row instead of overwriting it, so each deal is
  worked out with the rate in force on the day it closed. Deals that closed before any rate
  was set for that programme use the first rate set.
- **Earned:** every lead now in a "won" status (Deal Closed) earns commission for its owner.
  The closing day is the last status change into a won status (or the lead's last update for
  leads closed before TEG CRM). Percentages need the lead's deal value.
- **Who sees what:** the role's data scope on the menu - own, team, reporting line or all.
"""

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import invalid, not_found
from app.core.viewer_time import timezone_for
from app.models.configuration import LeadStatus, Program
from app.models.identity import User
from app.models.leads import Activity, Lead
from app.models.organization import Organization
from app.models.staff_commission import StaffCommissionRate
from app.repositories.audit_repository import add_audit_log
from app.schemas.staff_commission import (
    Amount,
    AppliedRate,
    CommissionDeal,
    ProgrammeRef,
    StaffCommissionOut,
    StaffRateIn,
    StaffRateOut,
    StaffRef,
    StaffTotal,
)
from app.services import settings_service
from app.services.access import CurrentUser, visible_user_ids

MENU = "staff_commission"
MAX_DEALS = 2000
CENT = Decimal("0.01")


def rate_at(rows: list[StaffCommissionRate], when: datetime) -> StaffCommissionRate | None:
    """The rate in force at ``when`` among one programme's versions for one person (or standard).

    Before the first version was set, the first version applies.
    """
    if not rows:
        return None
    ordered = sorted(rows, key=lambda r: r.created_at)
    for row in reversed(ordered):
        if row.created_at <= when:
            return row if row.ended_at is None or row.ended_at > when else None
    return ordered[0]


def commission_for(
    rate: StaffCommissionRate, deal_value: Decimal | None, currency: str
) -> Amount | None:
    """The commission a deal earns at ``rate`` (``None``: a percentage without a deal value)."""
    if rate.rate_type == "none":
        return Amount(currency=currency, amount=Decimal(0))
    if rate.rate_type == "fixed":
        return Amount(currency=rate.currency or currency, amount=Decimal(rate.rate_value))
    if deal_value is None:
        return None
    share = (Decimal(deal_value) * Decimal(rate.rate_value) / 100).quantize(CENT, ROUND_HALF_UP)
    return Amount(currency=currency, amount=share)


def _window(date_from: date, date_to: date, tz: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(tz)
    start = datetime.combine(date_from, time.min, tzinfo=zone)
    end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=zone)
    return start, end


async def overview(
    session: AsyncSession,
    current: CurrentUser,
    date_from: date | None,
    date_to: date | None,
    user_id: uuid.UUID | None,
) -> StaffCommissionOut:
    """Rates, staff in view and the commission earned between two days (inclusive)."""
    org = await session.get(Organization, current.organization_id)
    tz = timezone_for(org)
    today = datetime.now(ZoneInfo(tz)).date()
    date_from = date_from or today.replace(day=1)
    date_to = date_to or today
    if date_to < date_from:
        raise invalid("invalid_period", "The end date is before the start date.")
    if (date_to - date_from).days > 731:
        raise invalid("invalid_period", "Choose a period of two years or less.")
    start, end = _window(date_from, date_to, tz)
    default_currency = settings_service.read_rules(org).deal_value.currency if org else "USD"
    visible = await visible_user_ids(session, current, MENU)

    programmes = list(
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id, Program.is_active.is_(True))
            .order_by(Program.name)
        )
    )
    staff_query = select(User).where(User.organization_id == current.organization_id)
    staff_query = (
        staff_query.where(User.status != "archived")
        if visible is None
        else staff_query.where(User.id.in_(visible))
    )
    staff = list(await session.scalars(staff_query.order_by(User.full_name)))

    all_rates = list(
        await session.scalars(
            select(StaffCommissionRate).where(
                StaffCommissionRate.organization_id == current.organization_id
            )
        )
    )
    versions: dict[tuple[uuid.UUID, uuid.UUID | None], list[StaffCommissionRate]] = defaultdict(
        list
    )
    for row in all_rates:
        versions[(row.program_id, row.user_id)].append(row)
    shown_rates = [
        StaffRateOut.model_validate(row, from_attributes=True)
        for row in all_rates
        if row.is_active and (row.user_id is None or visible is None or row.user_id in visible)
    ]

    won = select(LeadStatus.id).where(
        LeadStatus.organization_id == current.organization_id, LeadStatus.is_won.is_(True)
    )
    last_won = (
        select(func.max(Activity.occurred_at))
        .where(
            Activity.lead_id == Lead.id,
            Activity.type == "status_change",
            Activity.to_status_id.in_(won),
        )
        .correlate(Lead)
        .scalar_subquery()
    )
    closed_at = func.coalesce(last_won, Lead.updated_at).label("closed_at")
    deal_query = (
        select(Lead, closed_at, Program.name, User)
        .join(User, User.id == Lead.owner_user_id)
        .outerjoin(Program, Program.id == Lead.program_id)
        .where(
            Lead.organization_id == current.organization_id,
            Lead.deleted_at.is_(None),
            Lead.status_id.in_(won),
            closed_at >= start,
            closed_at < end,
        )
        .order_by(closed_at.desc())
        .limit(MAX_DEALS)
    )
    if visible is not None:
        deal_query = deal_query.where(Lead.owner_user_id.in_(visible))
    if user_id is not None:
        deal_query = deal_query.where(Lead.owner_user_id == user_id)

    deals: list[CommissionDeal] = []
    totals: dict[uuid.UUID, dict] = {}
    for lead, closed, programme_name, owner in (await session.execute(deal_query)).all():
        currency = (lead.deal_currency or default_currency).upper()
        rate, applied, amount, issue = None, None, None, None
        if lead.program_id is None:
            issue = "no_programme"
        else:
            rate = rate_at(versions.get((lead.program_id, owner.id), []), closed)
            personal = rate is not None
            if rate is None:
                rate = rate_at(versions.get((lead.program_id, None), []), closed)
            if rate is None:
                issue = "no_rate"
            else:
                applied = AppliedRate(
                    rate_type=rate.rate_type,  # type: ignore[arg-type]
                    rate_value=rate.rate_value,
                    currency=rate.currency,
                    personal=personal,
                )
                amount = commission_for(rate, lead.deal_value, currency)
                if amount is None:
                    issue = "no_deal_value"
        ref = StaffRef(id=owner.id, full_name=owner.full_name, staff_code=owner.staff_code)
        deals.append(
            CommissionDeal(
                lead_id=lead.id,
                lead_name=lead.full_name,
                owner=ref,
                programme=programme_name,
                closed_at=closed,
                deal_value=lead.deal_value,
                deal_currency=lead.deal_currency or (default_currency if lead.deal_value else None),
                rate=applied,
                commission=amount,
                issue=issue,
            )
        )
        total = totals.setdefault(owner.id, {"user": ref, "deals": 0, "amounts": {}, "check": 0})
        total["deals"] += 1
        if amount is not None:
            sums = total["amounts"]
            sums[amount.currency] = sums.get(amount.currency, 0) + amount.amount
        if issue:
            total["check"] += 1

    return StaffCommissionOut(
        can_edit=current.can(MENU, "edit"),
        scope="all" if visible is None else current.scope(MENU),
        date_from=date_from,
        date_to=date_to,
        timezone=tz,
        default_currency=default_currency,
        programmes=[ProgrammeRef(id=p.id, name=p.name) for p in programmes],
        staff=[StaffRef(id=u.id, full_name=u.full_name, staff_code=u.staff_code) for u in staff],
        rates=shown_rates,
        totals=sorted(
            (
                StaffTotal(
                    user=t["user"],
                    deals=t["deals"],
                    amounts=[Amount(currency=c, amount=a) for c, a in sorted(t["amounts"].items())],
                    to_check=t["check"],
                )
                for t in totals.values()
            ),
            key=lambda t: t.user.full_name.lower(),
        ),
        deals=deals,
    )


async def set_rate(
    session: AsyncSession, request: Request, current: CurrentUser, body: StaffRateIn
) -> None:
    """Set or clear the standard rate for a programme, or one staff member's own rate."""
    program = await session.scalar(
        select(Program).where(
            Program.id == body.program_id, Program.organization_id == current.organization_id
        )
    )
    if program is None:
        raise not_found("Programme")
    person = None
    if body.user_id is not None:
        person = await session.scalar(
            select(User).where(
                User.id == body.user_id, User.organization_id == current.organization_id
            )
        )
        if person is None:
            raise not_found("Staff member")
    value, currency = Decimal(0), None
    if body.rate_type in ("percent", "fixed"):
        if body.rate_value is None:
            raise invalid("invalid_rate", "Enter a percentage or a fixed amount (0 or more).")
        value = body.rate_value
        if body.rate_type == "percent" and value > 100:
            raise invalid("invalid_rate", "A percentage can't be more than 100.")
        if body.rate_type == "fixed":
            if not body.currency:
                raise invalid("invalid_currency", "Choose the currency for a fixed amount.")
            currency = body.currency.upper()

    existing = await session.scalar(
        select(StaffCommissionRate).where(
            StaffCommissionRate.organization_id == current.organization_id,
            StaffCommissionRate.program_id == program.id,
            StaffCommissionRate.is_active.is_(True),
            StaffCommissionRate.user_id == body.user_id
            if body.user_id
            else StaffCommissionRate.user_id.is_(None),
        )
    )
    now = datetime.now(UTC)
    before = None
    if existing is not None:
        before = {
            "rate_type": existing.rate_type,
            "rate_value": str(existing.rate_value),
            "currency": existing.currency,
        }
        existing.is_active = False
        existing.ended_at = now
        await session.flush()
    after = None
    if body.rate_type is not None:
        session.add(
            StaffCommissionRate(
                organization_id=current.organization_id,
                user_id=body.user_id,
                program_id=program.id,
                rate_type=body.rate_type,
                rate_value=value,
                currency=currency,
                notes=(body.notes or "").strip() or None,
                changed_by_user_id=current.user.id,
                created_at=now,  # same clock as the old version's ended_at
            )
        )
        after = {"rate_type": body.rate_type, "rate_value": str(value), "currency": currency}
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="staff_commission_rate",
        entity_id=body.user_id or program.id,
        action="staff_personal_rate_set" if person else "staff_standard_rate_set",
        changes={
            "program": [None, program.name],
            "staff": [None, person.full_name] if person else None,
            "rate": [before, after],
        },
        request=request,
    )
    await session.commit()
