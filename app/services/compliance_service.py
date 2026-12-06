"""Business Formation, phase 2: renewal, CT and VAT reminders.

Each company has at most one open cycle per obligation (``compliance_events``), and each
cycle has its reminder phases (``compliance_reminders``):

=================  =========================================  =========================
Obligation         Phases before the due date                 Next cycle when done
=================  =========================================  =========================
Licence renewal    2 months, 1 month, 15 days, 7 days         renewal date + 1 year
CT filing          4 months, 2 months, 1 month, 15 days       CT filing date + 1 year
VAT filing         1 month, 15 days                           due date + 3 months
=================  =========================================  =========================

- Months are calendar months held to the month end (``app.core.dates``).
- A daily job at 08:00 Dubai releases phases whose date has come; each release makes sure
  the cycle has one open task (type renewal / ct_filing / vat_filing) for the lead owner.
- A record entered late fires only its most recent missed phase, straight away.
- Pop-ups go to the lead's current owner (Super Admin when the lead has no owner).
- Mark done (Renewed / Filed) closes the cycle and opens the next; Liquidate ends all.
- Overdue (phase 3): from the day after the due date the item shows every day until it is
  done, skipped or liquidated. The owner keeps getting it, and it escalates to the owner's
  manager (Reports to), or to the Super Admins when the owner has no manager. Each person
  has their own pop-up (phases ``overdue`` and ``escalated``).
- Skip (manager, Super Admin; reason required) closes the cycle like Mark done. Reopen
  (Super Admin) brings back a done or skipped cycle, or a liquidated company.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months, next_quarterly
from app.core.errors import forbidden, invalid, not_found
from app.models.business import BusinessEntity, ComplianceEvent, ComplianceReminder
from app.models.identity import Role, User
from app.models.leads import Activity, Lead, Task
from app.models.logs import JobRun
from app.models.organization import Organization
from app.repositories.audit_repository import add_audit_log
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.lead_service import get_lead

Kind = Literal["renewal", "ct_filing", "vat_filing"]
KINDS: tuple[Kind, ...] = ("renewal", "ct_filing", "vat_filing")
TASK_TYPES = set(KINDS)
LABEL = {"renewal": "Licence renewal", "ct_filing": "CT filing", "vat_filing": "VAT filing"}
DONE_LABEL = {"renewal": "Renewed", "ct_filing": "Filed", "vat_filing": "Filed"}
OUTCOME = {"renewal": "renewed", "ct_filing": "filed", "vat_filing": "filed"}
# (phase, months before, days before)
PHASES: dict[str, list[tuple[str, int, int]]] = {
    "renewal": [("2_months", 2, 0), ("1_month", 1, 0), ("15_days", 0, 15), ("7_days", 0, 7)],
    "ct_filing": [("4_months", 4, 0), ("2_months", 2, 0), ("1_month", 1, 0), ("15_days", 0, 15)],
    "vat_filing": [("1_month", 1, 0), ("15_days", 0, 15)],
}
PHASE_LABEL = {
    "4_months": "4 months before", "2_months": "2 months before", "1_month": "1 month before",
    "15_days": "15 days before", "7_days": "7 days before",
    "overdue": "overdue", "escalated": "escalated",
}  # fmt: skip
RELEASE_HOUR = 8  # the daily job runs at 08:00 in the organisation's timezone (Dubai)


def _zone(org: Organization | None) -> ZoneInfo:
    return ZoneInfo((org.timezone if org else None) or "Asia/Dubai")


def org_today(org: Organization | None) -> date:
    """Today in the organisation's timezone (the job's calendar)."""
    return now_utc().astimezone(_zone(org)).date()


def fire_date(kind: str, months: int, days: int, due: date) -> date:
    """When a phase fires: ``months`` calendar months, or ``days`` days, before ``due``."""
    return add_months(due, -months) if months else due - timedelta(days=days)


def desired_due(entity: BusinessEntity, kind: str, today: date) -> date | None:
    """The due date the open cycle of ``kind`` should have, from the company's dates."""
    if kind == "renewal":
        return entity.renewal_date
    if kind == "ct_filing":
        return entity.ct_filing_date
    first = entity.vat_first_filing_date
    if first is None:
        return None
    return first if first >= today else next_quarterly(first, today)


# --- Scheduling ---------------------------------------------------------------------------


async def _open_event(
    session: AsyncSession, entity_id: uuid.UUID, kind: str
) -> ComplianceEvent | None:
    return await session.scalar(
        select(ComplianceEvent).where(
            ComplianceEvent.entity_id == entity_id,
            ComplianceEvent.kind == kind,
            ComplianceEvent.status == "open",
        )
    )


async def close_cycle(
    session: AsyncSession, event: ComplianceEvent, status: str, user_id: uuid.UUID | None,
    *, outcome: str | None = None, reason: str | None = None,
) -> None:  # fmt: skip
    """Close a cycle: stop its reminders and complete its task."""
    now = now_utc()
    event.status, event.outcome, event.skip_reason = status, outcome, reason
    event.closed_at, event.closed_by_user_id = now, user_id
    await session.execute(
        update(ComplianceReminder)
        .where(ComplianceReminder.event_id == event.id, ComplianceReminder.cancelled_at.is_(None))
        .values(cancelled_at=now)
    )
    if event.task_id:
        task = await session.get(Task, event.task_id)
        if task is not None and task.completed_at is None:
            task.completed_at, task.completed_by_user_id = now, user_id
    await session.flush()


async def open_cycle(
    session: AsyncSession, entity: BusinessEntity, kind: str, due: date, today: date
) -> ComplianceEvent:
    """Open a cycle with its reminder phases. Of phases already past, only the latest fires."""
    event = ComplianceEvent(
        organization_id=entity.organization_id, entity_id=entity.id, kind=kind, due_date=due,
        status="open",
    )  # fmt: skip
    session.add(event)
    await session.flush()
    phases = [(name, fire_date(kind, m, d, due)) for name, m, d in PHASES[kind]]
    past = [fire for _, fire in phases if fire <= today]
    latest_past = max(past) if past else None
    now = now_utc()
    for name, fire in phases:
        session.add(
            ComplianceReminder(
                organization_id=entity.organization_id,
                event_id=event.id,
                phase=name,
                fire_on=fire,
                cancelled_at=now if fire <= today and fire != latest_past else None,
            )  # fmt: skip
        )
    await session.flush()
    return event


async def schedule(
    session: AsyncSession, entity: BusinessEntity, today: date, kinds: tuple[str, ...] = KINDS
) -> None:
    """Make the open cycles match the company's dates (reschedules a changed date)."""
    for kind in kinds:
        current = await _open_event(session, entity.id, kind)
        due = desired_due(entity, kind, today) if entity.status == "active" else None
        if current is not None and (due is None or current.due_date != due):
            await close_cycle(session, current, "cancelled", None)
            current = None
        if current is None and due is not None:
            await open_cycle(session, entity, kind, due, today)


# --- Releasing reminders (daily job, and at once for late entries) ------------------------


async def _super_admin(session: AsyncSession, org_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .where(User.organization_id == org_id, Role.key == "super_admin", User.status == "active")
        .order_by(User.created_at)
        .limit(1)
    )


def _task_due(due: date, org: Organization | None) -> datetime:
    return datetime.combine(due, time(9, 0), tzinfo=_zone(org)).astimezone(UTC)


async def release_due(
    session: AsyncSession, org: Organization, today: date, entity_id: uuid.UUID | None = None
) -> int:
    """Release every phase whose date has come; idempotent (released phases are skipped)."""
    query = (
        select(ComplianceReminder, ComplianceEvent, BusinessEntity, Lead)
        .join(ComplianceEvent, ComplianceEvent.id == ComplianceReminder.event_id)
        .join(BusinessEntity, BusinessEntity.id == ComplianceEvent.entity_id)
        .join(Lead, Lead.id == BusinessEntity.lead_id)
        .where(
            ComplianceReminder.organization_id == org.id,
            ComplianceReminder.released_at.is_(None),
            ComplianceReminder.cancelled_at.is_(None),
            ComplianceReminder.fire_on <= today,
            ComplianceEvent.status == "open",
            BusinessEntity.status == "active",
            BusinessEntity.deleted_at.is_(None),
            Lead.deleted_at.is_(None),
        )
        .order_by(ComplianceReminder.fire_on)
        .with_for_update(of=ComplianceReminder, skip_locked=True)
    )
    if entity_id is not None:
        query = query.where(BusinessEntity.id == entity_id)
    rows = (await session.execute(query)).unique().all()
    admin: uuid.UUID | None = None
    now = now_utc()
    for reminder, event, entity, lead in rows:
        recipient = lead.owner_user_id
        if recipient is None:
            admin = admin or await _super_admin(session, org.id)
            recipient = admin
        reminder.released_at, reminder.recipient_user_id = now, recipient
        if event.task_id is None:
            task = Task(
                organization_id=org.id, lead_id=lead.id, assigned_to_user_id=recipient,
                type=event.kind, due_at=_task_due(event.due_date, org),
                notes=f"{entity.company_name}, due {event.due_date:%d %b %Y}",
            )  # fmt: skip
            session.add(task)
            await session.flush()
            event.task_id = task.id
            if lead.next_task_due_at is None or task.due_at < lead.next_task_due_at:
                lead.next_task_due_at = task.due_at
        reminder.task_id = event.task_id
    await session.flush()
    return len(rows)


async def after_change(
    session: AsyncSession, entity: BusinessEntity, kinds: tuple[str, ...] = KINDS
) -> None:
    """Reschedule a company's cycles and release anything already due (late entries)."""
    org = await session.get(Organization, entity.organization_id)
    assert org is not None
    today = org_today(org)
    await schedule(session, entity, today, kinds)
    await release_due(session, org, today, entity.id)
    await escalate(session, org, today, entity.id)


async def _daily(
    session: AsyncSession, event: ComplianceEvent, phase: str, recipient: uuid.UUID | None,
    org: Organization, today: date,
) -> None:  # fmt: skip
    """(Re)show an overdue pop-up today: one row per cycle and phase, released once a day."""
    reminder = await session.scalar(
        select(ComplianceReminder).where(
            ComplianceReminder.event_id == event.id, ComplianceReminder.phase == phase
        )
    )
    if reminder is None:
        reminder = ComplianceReminder(
            organization_id=event.organization_id, event_id=event.id, phase=phase, fire_on=today
        )
        session.add(reminder)
    start_of_today = datetime.combine(today, time.min, tzinfo=_zone(org))
    if reminder.released_at is None or reminder.released_at < start_of_today:
        reminder.released_at, reminder.fire_on = now_utc(), today
        reminder.acknowledged_at = reminder.snoozed_until = reminder.cancelled_at = None
    reminder.recipient_user_id = recipient
    reminder.task_id = event.task_id


async def escalate(
    session: AsyncSession, org: Organization, today: date, entity_id: uuid.UUID | None = None
) -> int:
    """Overdue cycles: daily pop-up for the owner, and for the manager or Super Admins."""
    query = (
        select(ComplianceEvent, BusinessEntity, Lead)
        .join(BusinessEntity, BusinessEntity.id == ComplianceEvent.entity_id)
        .join(Lead, Lead.id == BusinessEntity.lead_id)
        .where(
            ComplianceEvent.organization_id == org.id,
            ComplianceEvent.status == "open",
            ComplianceEvent.due_date < today,
            BusinessEntity.status == "active",
            BusinessEntity.deleted_at.is_(None),
            Lead.deleted_at.is_(None),
        )
    )
    if entity_id is not None:
        query = query.where(BusinessEntity.id == entity_id)
    rows = (await session.execute(query)).unique().all()
    now = now_utc()
    for event, _entity, lead in rows:
        # The countdown pop-ups are replaced by the daily overdue one.
        await session.execute(
            update(ComplianceReminder)
            .where(
                ComplianceReminder.event_id == event.id,
                ComplianceReminder.phase.not_in(("overdue", "escalated")),
                ComplianceReminder.acknowledged_at.is_(None),
            )
            .values(acknowledged_at=now)
        )
        await _daily(session, event, "overdue", lead.owner_user_id, org, today)
        if lead.owner_user_id is not None:  # (no owner: the Super Admins already get it)
            owner = await session.get(User, lead.owner_user_id)
            manager = owner.reports_to_user_id if owner else None
            if manager is not None:
                boss = await session.get(User, manager)
                manager = manager if boss is not None and boss.status == "active" else None
            # recipient None on an escalated pop-up = every Super Admin
            await _daily(session, event, "escalated", manager, org, today)
            event.escalated_at = event.escalated_at or now
    await session.flush()
    return len(rows)


async def run_daily(session: AsyncSession) -> dict[str, int]:
    """The 08:00 Dubai job: heal missing cycles, then release due phases, per organisation."""
    results: dict[str, int] = {}
    for org in (await session.scalars(select(Organization))).all():
        run = JobRun(organization_id=org.id, job_name="compliance_reminders", status="running")
        session.add(run)
        await session.flush()
        today = org_today(org)
        try:
            entities = (
                await session.scalars(
                    select(BusinessEntity).where(
                        BusinessEntity.organization_id == org.id,
                        BusinessEntity.status == "active",
                        BusinessEntity.deleted_at.is_(None),
                    )
                )
            ).unique()
            for entity in entities:
                await schedule(session, entity, today)
            released = await release_due(session, org, today)
            overdue = await escalate(session, org, today)
            run.status, run.items_processed = "succeeded", released + overdue
            run.meta = {"released": released, "overdue": overdue}
        except Exception as exc:  # recorded, then re-raised so the job shows as failed
            run.status, run.error = "failed", str(exc)[:500]
            run.finished_at = now_utc()
            await session.commit()
            raise
        run.finished_at = now_utc()
        await session.commit()
        results[org.slug] = released
    return results


# --- Rights -------------------------------------------------------------------------------


async def can_act(session: AsyncSession, current: CurrentUser, lead: Lead) -> bool:
    """Lead owner, the owner's manager (Reports to) or a Super Admin (requirements, Rights)."""
    if current.user.role.key == "super_admin":
        return True
    if lead.owner_user_id is None:
        return False
    if lead.owner_user_id == current.user.id:
        return True
    owner = await session.get(User, lead.owner_user_id)
    return owner is not None and owner.reports_to_user_id == current.user.id


def is_super_admin(current: CurrentUser) -> bool:
    """Super Admin has the final say on every item (requirements, Rights)."""
    return current.user.role.key == "super_admin"


async def can_skip(session: AsyncSession, current: CurrentUser, lead: Lead) -> bool:
    """Skip a cycle: the owner's manager (Reports to, read now) or a Super Admin."""
    if is_super_admin(current):
        return True
    if lead.owner_user_id is None or lead.owner_user_id == current.user.id:
        return False
    owner = await session.get(User, lead.owner_user_id)
    return owner is not None and owner.reports_to_user_id == current.user.id


def _visible_to(current: CurrentUser) -> Any:
    """Who sees a pop-up.

    The lead's current owner (Super Admin when it has none). Escalated pop-ups go to the
    manager they were escalated to, or to every Super Admin when there's none.
    """
    mine = Lead.owner_user_id == current.user.id
    escalated = ComplianceReminder.phase == "escalated"
    to_me = ComplianceReminder.recipient_user_id == current.user.id
    if is_super_admin(current):
        return or_(
            and_(~escalated, or_(mine, Lead.owner_user_id.is_(None))),
            # every Super Admin, except the owner (who already has the daily overdue pop-up)
            and_(
                escalated,
                or_(to_me, and_(ComplianceReminder.recipient_user_id.is_(None), ~mine)),
            ),
        )
    return or_(and_(~escalated, mine), and_(escalated, to_me))


# --- Pop-ups ------------------------------------------------------------------------------


@dataclass
class ReminderRow:
    """One released reminder with what the pop-up shows."""

    reminder: ComplianceReminder
    event: ComplianceEvent
    entity: BusinessEntity
    lead: Lead


async def visible_reminders(
    session: AsyncSession,
    current: CurrentUser,
    *,
    pending_only: bool,
    since: datetime | None = None,
) -> list[ReminderRow]:
    """Released reminders for this user; ``pending_only`` = not closed or snoozed (pop-ups)."""
    conditions = [
        ComplianceReminder.organization_id == current.organization_id,
        ComplianceReminder.released_at.is_not(None),
        ComplianceReminder.cancelled_at.is_(None),
        ComplianceEvent.status == "open",
        BusinessEntity.status == "active",
        BusinessEntity.deleted_at.is_(None),
        Lead.deleted_at.is_(None),
        _visible_to(current),
    ]
    if pending_only:
        conditions += [
            ComplianceReminder.acknowledged_at.is_(None),
            or_(ComplianceReminder.snoozed_until.is_(None),
                ComplianceReminder.snoozed_until <= now_utc()),
        ]  # fmt: skip
    if since is not None:
        conditions.append(ComplianceReminder.released_at >= since)
    rows = await session.execute(
        select(ComplianceReminder, ComplianceEvent, BusinessEntity, Lead)
        .join(ComplianceEvent, ComplianceEvent.id == ComplianceReminder.event_id)
        .join(BusinessEntity, BusinessEntity.id == ComplianceEvent.entity_id)
        .join(Lead, Lead.id == BusinessEntity.lead_id)
        .where(and_(*conditions))
        .order_by(ComplianceEvent.due_date, ComplianceReminder.released_at)
        .limit(50)
    )
    return [ReminderRow(*row) for row in rows.unique().all()]


async def _own_reminder(
    session: AsyncSession, current: CurrentUser, reminder_id: uuid.UUID
) -> ComplianceReminder:
    rows = await visible_reminders(session, current, pending_only=False)
    reminder = next((r.reminder for r in rows if r.reminder.id == reminder_id), None)
    if reminder is None:
        raise not_found("Reminder")
    return reminder


async def acknowledge(session: AsyncSession, current: CurrentUser, reminder_id: uuid.UUID) -> None:
    """Close the pop-up for this phase (the next phase still fires on its date)."""
    reminder = await _own_reminder(session, current, reminder_id)
    reminder.acknowledged_at = now_utc()
    await session.commit()


async def snooze(session: AsyncSession, current: CurrentUser, reminder_id: uuid.UUID) -> None:
    """Remind me tomorrow: hide the pop-up until 08:00 tomorrow (organisation time)."""
    reminder = await _own_reminder(session, current, reminder_id)
    org = await session.get(Organization, current.organization_id)
    tomorrow = org_today(org) + timedelta(days=1)
    reminder.snoozed_until = datetime.combine(tomorrow, time(RELEASE_HOUR), tzinfo=_zone(org))
    await session.commit()


# --- Actions ------------------------------------------------------------------------------


def _timeline(
    session: AsyncSession, current: CurrentUser, lead: Lead, type_: str, meta: dict[str, Any]
) -> None:
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=current.user.id,
            type=type_,
            occurred_at=now_utc(),
            meta=meta,
        )  # fmt: skip
    )


async def _event(
    session: AsyncSession, current: CurrentUser, event_id: uuid.UUID
) -> tuple[ComplianceEvent, BusinessEntity, Lead]:
    event = await session.get(ComplianceEvent, event_id, populate_existing=True)
    if event is None or event.organization_id != current.organization_id:
        raise not_found("Reminder")
    entity = event.entity
    lead = await get_lead(session, current, entity.lead_id)
    return event, entity, lead


async def mark_done(
    session: AsyncSession, current: CurrentUser, event_id: uuid.UUID
) -> ComplianceEvent:
    """Renewed / Filed: close this cycle and open the next (renewal/CT +1 year, VAT +3 months)."""
    event, entity, lead = await _event(session, current, event_id)
    if not await can_act(session, current, lead):
        raise forbidden("Only the lead owner, their manager or a Super Admin can mark this done.")
    return await _finish(session, current, event, entity, lead, "done", None, None)


async def skip(
    session: AsyncSession, request: Request, current: CurrentUser, event_id: uuid.UUID, reason: str
) -> ComplianceEvent:
    """Skip this cycle (reason required): closes it as Skipped and schedules the next one."""
    event, entity, lead = await _event(session, current, event_id)
    if not await can_skip(session, current, lead):
        raise forbidden("Only the owner's manager or a Super Admin can skip this.")
    return await _finish(session, current, event, entity, lead, "skipped", reason, request)


async def _finish(
    session: AsyncSession, current: CurrentUser, event: ComplianceEvent, entity: BusinessEntity,
    lead: Lead, status: str, reason: str | None, request: Request | None,
) -> ComplianceEvent:  # fmt: skip
    """Close the cycle (done or skipped) and open the next one."""
    if event.status != "open":
        raise invalid("not_open", "This one is already closed.")
    outcome = OUTCOME[event.kind] if status == "done" else None
    await close_cycle(session, event, status, current.user.id, outcome=outcome, reason=reason)
    if event.kind == "renewal":
        entity.renewal_date = add_months(event.due_date, 12)
        next_due = entity.renewal_date
    elif event.kind == "ct_filing":
        entity.ct_filing_date = add_months(event.due_date, 12)
        next_due = entity.ct_filing_date
    else:
        next_due = add_months(event.due_date, 3)
    org = await session.get(Organization, current.organization_id)
    today = org_today(org)
    if entity.status == "active":
        await open_cycle(session, entity, event.kind, next_due, today)
        assert org is not None
        await release_due(session, org, today, entity.id)
        await escalate(session, org, today, entity.id)
    meta = {
        "company": entity.company_name, "obligation": event.kind, "label": LABEL[event.kind],
        "outcome": event.outcome, "due_date": str(event.due_date), "next_due": str(next_due),
    }  # fmt: skip
    if status == "skipped":
        meta["reason"] = reason
        _timeline(session, current, lead, "compliance_skipped", meta)
        _audit(session, request, current, entity, "skip", {
            "obligation": [None, event.kind], "due_date": [None, str(event.due_date)],
            "reason": [None, reason],
        })  # fmt: skip
    else:
        _timeline(session, current, lead, "compliance_done", meta)
    await session.commit()
    return event


def _audit(
    session: AsyncSession, request: Request | None, current: CurrentUser,
    entity: BusinessEntity, action: str, changes: dict[str, Any],
) -> None:  # fmt: skip
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="business_entity",
        entity_id=entity.id,
        action=action,
        changes=changes,
        request=request,
    )


async def reopen_cycle(
    session: AsyncSession, request: Request, current: CurrentUser, event_id: uuid.UUID
) -> ComplianceEvent:
    """Super Admin: bring back a done or skipped renewal / filing (its next cycle is removed)."""
    if not is_super_admin(current):
        raise forbidden("Only a Super Admin can reopen.")
    event, entity, lead = await _event(session, current, event_id)
    if event.status not in ("done", "skipped"):
        raise invalid("not_closed", "Only a done or skipped renewal or filing can be reopened.")
    if entity.status != "active":
        raise invalid("company_liquidated", "Reopen the company first.")
    current_open = await _open_event(session, entity.id, event.kind)
    if current_open is not None:
        await close_cycle(session, current_open, "cancelled", current.user.id)
    if event.kind == "renewal":
        entity.renewal_date = event.due_date
    elif event.kind == "ct_filing":
        entity.ct_filing_date = event.due_date
    before = event.status
    event.status, event.outcome, event.skip_reason = "open", None, None
    event.closed_at = event.closed_by_user_id = event.escalated_at = None
    await session.flush()
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    today = org_today(org)
    reminders = list(
        await session.scalars(
            select(ComplianceReminder).where(ComplianceReminder.event_id == event.id)
        )
    )
    past = [r.fire_on for r in reminders if r.fire_on <= today and r.phase in dict.fromkeys(
        name for name, _, _ in PHASES[event.kind])]  # fmt: skip
    latest = max(past) if past else None
    now = now_utc()
    for reminder in reminders:
        reminder.acknowledged_at = reminder.snoozed_until = reminder.released_at = None
        countdown = reminder.phase not in ("overdue", "escalated")
        keep = countdown and (reminder.fire_on > today or reminder.fire_on == latest)
        reminder.cancelled_at = None if keep else now
    if event.task_id:
        task = await session.get(Task, event.task_id)
        if task is not None:
            task.completed_at = task.completed_by_user_id = None
    await session.flush()
    await release_due(session, org, today, entity.id)
    await escalate(session, org, today, entity.id)
    _timeline(session, current, lead, "compliance_reopened", {
        "company": entity.company_name, "obligation": event.kind, "label": LABEL[event.kind],
        "due_date": str(event.due_date), "was": before,
    })  # fmt: skip
    _audit(session, request, current, entity, "reopen",
           {"obligation": [None, event.kind], "status": [before, "open"]})  # fmt: skip
    await session.commit()
    return event


async def reopen_company(
    session: AsyncSession, request: Request, current: CurrentUser, entity_id: uuid.UUID
) -> BusinessEntity:
    """Super Admin: undo a liquidation; reminders start again from the company's dates."""
    if not is_super_admin(current):
        raise forbidden("Only a Super Admin can reopen.")
    entity = await session.get(BusinessEntity, entity_id, populate_existing=True)
    if entity is None or entity.organization_id != current.organization_id or entity.deleted_at:
        raise not_found("Company")
    lead = await get_lead(session, current, entity.lead_id)
    if entity.status != "liquidated":
        raise invalid("not_liquidated", "This company isn't liquidated.")
    entity.status, entity.liquidated_at, entity.liquidated_by_user_id = "active", None, None
    await session.flush()
    await after_change(session, entity)
    _timeline(session, current, lead, "compliance_reopened",
              {"company": entity.company_name, "was": "liquidated"})  # fmt: skip
    _audit(session, request, current, entity, "reopen", {"status": ["liquidated", "active"]})
    await session.commit()
    return entity


async def liquidate(
    session: AsyncSession, request: Request, current: CurrentUser, entity_id: uuid.UUID
) -> BusinessEntity:
    """Mark a company liquidated: no renewal, CT or VAT reminder fires for it again."""
    entity = await session.get(BusinessEntity, entity_id, populate_existing=True)
    if entity is None or entity.organization_id != current.organization_id or entity.deleted_at:
        raise not_found("Company")
    lead = await get_lead(session, current, entity.lead_id)
    if not await can_act(session, current, lead):
        raise forbidden("Only the lead owner, their manager or a Super Admin can liquidate it.")
    if entity.status == "liquidated":
        raise invalid("already_liquidated", "This company is already liquidated.")
    entity.status, entity.liquidated_at, entity.liquidated_by_user_id = (
        "liquidated", now_utc(), current.user.id,
    )  # fmt: skip
    for event in (
        await session.scalars(
            select(ComplianceEvent).where(
                ComplianceEvent.entity_id == entity.id, ComplianceEvent.status == "open"
            )
        )
    ).unique():
        await close_cycle(session, event, "cancelled", current.user.id)
    _timeline(session, current, lead, "company_liquidated", {"company": entity.company_name})
    _audit(session, request, current, entity, "liquidate", {"status": ["active", "liquidated"]})
    await session.commit()
    return entity


async def open_events(
    session: AsyncSession, entity_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[ComplianceEvent]]:
    """Open cycles per company (for the company card and list)."""
    if not entity_ids:
        return {}
    rows = await session.scalars(
        select(ComplianceEvent)
        .where(ComplianceEvent.entity_id.in_(entity_ids), ComplianceEvent.status == "open")
        .order_by(ComplianceEvent.due_date)
    )
    result: dict[uuid.UUID, list[ComplianceEvent]] = {}
    for event in rows.unique():
        result.setdefault(event.entity_id, []).append(event)
    return result


async def closed_events(
    session: AsyncSession, entity_ids: list[uuid.UUID], per_company: int = 6
) -> dict[uuid.UUID, list[ComplianceEvent]]:
    """Recently done or skipped cycles per company (for history and Reopen)."""
    if not entity_ids:
        return {}
    rows = await session.scalars(
        select(ComplianceEvent)
        .where(
            ComplianceEvent.entity_id.in_(entity_ids),
            ComplianceEvent.status.in_(("done", "skipped")),
        )
        .order_by(ComplianceEvent.closed_at.desc())
    )
    result: dict[uuid.UUID, list[ComplianceEvent]] = {}
    for event in rows.unique():
        bucket = result.setdefault(event.entity_id, [])
        if len(bucket) < per_company:
            bucket.append(event)
    return result
