"""Processing P2: what happens when a file enters a stage (stage rules, PR-S4).

Entering a stage always sets the stage's due date (the Dubai date it was entered plus the
stage's expected days). A Super Admin can also give a stage rules in Settings › Processing
Stages:

* **Task**: a task on the file, due ``task_due_days`` after entering (the stage's expected
  days when empty, otherwise the same day), for the case manager; the Head of Processing
  when the file has none (decided 19 Dec 2026).
* **Notify**: the case manager, the sales owner and/or the Head of Processing get a bell
  notification. Whoever made the move is never notified of their own move.

Imported files take the due date but not the rules, so an import doesn't flood anyone.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.configuration import LeadStatus
from app.models.identity import Role, User
from app.models.leads import Activity, Task
from app.models.processing import ProcessingFile, TemplateStage

HEAD_OFFICE_TZ = ZoneInfo("Asia/Dubai")
TASK_DUE_TIME = time(18, 0)
"""File tasks are due at the end of the Dubai working day."""


def local_date(moment: datetime) -> date:
    """The Dubai date of ``moment``."""
    return moment.astimezone(HEAD_OFFICE_TZ).date()


def due_at(day: date) -> datetime:
    """When a file task due on ``day`` is due."""
    return datetime.combine(day, TASK_DUE_TIME, tzinfo=HEAD_OFFICE_TZ)


async def heads_of_processing(
    session: AsyncSession, organization_id: uuid.UUID, office_id: uuid.UUID | None
) -> list[uuid.UUID]:
    """Active Heads of Processing: those in the file's office, or all of them if none there."""
    role_ids = select(Role.id).where(
        Role.organization_id == organization_id, Role.key == "head_of_processing"
    )
    rows = (
        await session.execute(
            select(User.id, User.staff_location_id)
            .where(
                User.organization_id == organization_id,
                User.status == "active",
                User.archived_at.is_(None),
                or_(User.role_id.in_(role_ids), User.second_role_id.in_(role_ids)),
            )
            .order_by(User.full_name)
        )
    ).all()
    local = [user_id for user_id, office in rows if office_id and office == office_id]
    return local or [user_id for user_id, _ in rows]


@dataclass
class Entered:
    """What entering a stage did."""

    task: Task | None = None
    notified: list[uuid.UUID] = field(default_factory=list)


async def enter_stage(
    session: AsyncSession,
    file: ProcessingFile,
    stage: TemplateStage,
    actor_id: uuid.UUID | None,
    now: datetime,
    *,
    rules: bool = True,
) -> Entered:
    """Set the stage due date and, with ``rules``, run the stage's task and notify rules."""
    today = local_date(now)
    file.paused_seconds = 0  # a new stage starts a new clock (still paused if on hold)
    if file.paused_at is not None:
        file.paused_at = now
    file.stage_due_on = (
        today + timedelta(days=stage.expected_days) if stage.expected_days is not None else None
    )
    result = Entered()
    if not rules:
        return result
    heads: list[uuid.UUID] | None = None
    if stage.task_title:
        assignee = file.case_manager_user_id
        if assignee is None:
            heads = await heads_of_processing(session, file.organization_id, file.office_id)
            assignee = heads[0] if heads else None
        days = stage.task_due_days if stage.task_due_days is not None else stage.expected_days
        result.task = Task(
            organization_id=file.organization_id,
            file_id=file.id,
            lead_id=None,
            assigned_to_user_id=assignee,
            type="processing",
            title=stage.task_title,
            due_at=due_at(today + timedelta(days=days or 0)),
            created_from="stage_rule",
            created_by_user_id=actor_id,
        )
        session.add(result.task)
    people: list[uuid.UUID | None] = []
    if result.task is not None:
        people.append(result.task.assigned_to_user_id)  # a new task is worth a bell line
    for who in stage.notify or []:
        if who == "case_manager":
            people.append(file.case_manager_user_id)
        elif who == "sales_owner":
            people.append(file.sales_owner_user_id)
        elif who == "head_of_processing":
            if heads is None:
                heads = await heads_of_processing(session, file.organization_id, file.office_id)
            people.extend(heads)
    result.notified = list(dict.fromkeys(p for p in people if p and p != actor_id))
    return result


async def deal_won_at(
    session: AsyncSession, lead_id: uuid.UUID, before: datetime
) -> datetime | None:
    """When the lead last moved to a won status (on or before ``before``)."""
    return await session.scalar(
        select(Activity.occurred_at)
        .join(LeadStatus, LeadStatus.id == Activity.to_status_id)
        .where(
            Activity.lead_id == lead_id,
            Activity.type == "status_change",
            LeadStatus.is_won.is_(True),
            Activity.occurred_at <= before,
        )
        .order_by(Activity.occurred_at.desc())
        .limit(1)
    )


def handover_days(file: ProcessingFile) -> int | None:
    """Whole days from the deal being won to the file being opened."""
    if file.deal_won_at is None:
        return None
    return max(0, (file.opened_at - file.deal_won_at).days)
