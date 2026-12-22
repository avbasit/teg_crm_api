"""Processing P4: alerts on processing files, escalation, snooze, RFEs, At Risk.

An hourly job (and any change to an authority query) works out which alerts should exist
now, from the spec's alert table with TEG's thresholds (Settings › Alert Rules):

- Stage overrun: case manager amber at 80% and red at 100% of the stage's time; Head of
  Processing at 120%; Super Admin at 150%.
- Required documents missing: case manager after 7 days; sales owner after 14 days.
- Document expiring: case manager 30 and 7 days before (and once expired); Head of
  Processing if it has expired and has not been submitted.
- Authority query (RFE): case manager on entry and 7 and 2 days before the deadline; Head of
  Processing 2 days before if it is not answered.
- No activity: case manager after 10 days; Head of Processing after 20 days.
- Renewal due (P8): an applicant's "Valid until" date is 90, 60 and 30 days away: case
  manager and sales owner; Head of Processing at 30 days (and once expired). All of them
  stop once a renewal file is opened from the file.

A file without a case manager sends the case manager's alerts to the Head of Processing.
The "Director" step is the Super Admin (decided 20 Dec 2026).

Each alert has a key (what it is about, the threshold, the recipient), so it is raised once
and re-raised only when something new happens (a new stage, a new expiry date, new
inactivity). An alert whose condition has cleared (the file moved on, the document came in,
the query was answered) is cancelled; a higher level replaces a lower one for the same
person. New alerts go to the bell (pop-up), and by email and to phones for people who
switched those on.

The recipient acknowledges an alert or snoozes it (up to 3 days, with a reason; logged).
"""

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape
from typing import Any

from fastapi import Request
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import invalid, not_found
from app.integrations import push as push_module
from app.integrations.email import Message, email_configured, get_email
from app.models.business import Alert
from app.models.identity import Role, User
from app.models.logs import JobRun
from app.models.organization import Organization
from app.models.processing import (
    Applicant,
    AuthorityQuery,
    FileActivity,
    FileDocument,
    ProcessingFile,
    PushSubscription,
)
from app.repositories.audit_repository import add_audit_log
from app.services import bell_push, partner_email, processing_checklist, processing_sla
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_rules import heads_of_processing, local_date

log = logging.getLogger(__name__)
CLOSED = processing_sla.CLOSED
SOURCE = "processing"
SUBJECT = "processing_file"
MAX_PUSH_PER_RUN = 5
RENEWAL_DAYS = (90, 60, 30)
NOT_RENEWABLE = ("draft", "refused", "withdrawn")


# --- Rules (Settings › Alert Rules) ----------------------------------------------------------


async def get_rules(session: AsyncSession, current: CurrentUser) -> dict[str, int | None]:
    """The organisation's alert thresholds (defaults where none are saved)."""
    org = await session.get(Organization, current.organization_id)
    return processing_sla.rules_of(org.settings if org else None)


LIMITS: dict[str, tuple[int, int]] = {
    "sla_amber_pct": (1, 1000),
    "sla_red_pct": (1, 1000),
    "sla_hop_pct": (1, 1000),
    "sla_director_pct": (1, 1000),
    "docs_missing_cm_days": (1, 365),
    "docs_missing_sales_days": (1, 365),
    "doc_expiring_first_days": (1, 365),
    "doc_expiring_second_days": (1, 365),
    "doc_expired_hop": (0, 1),
    "rfe_first_days": (0, 365),
    "rfe_second_days": (0, 365),
    "rfe_hop_days": (0, 365),
    "idle_cm_days": (1, 365),
    "idle_hop_days": (1, 365),
    "snooze_max_days": (1, 30),
    "payment_due_alert": (0, 1),
    "payment_hop_days": (1, 365),
}


async def save_rules(
    session: AsyncSession, request: Request, current: CurrentUser, rules: dict[str, int | None]
) -> dict[str, int | None]:
    """Save the thresholds (empty = that alert is off; snooze always has a maximum)."""
    clean: dict[str, int | None] = {}
    for key, (low, high) in LIMITS.items():
        value = rules.get(key)
        if value is None:
            if key == "snooze_max_days":
                raise invalid("snooze_max_required", "Give the longest snooze in days.")
            clean[key] = None
            continue
        if not low <= int(value) <= high:
            raise invalid("rule_out_of_range", f"{key.replace('_', ' ')}: {low} to {high}.")
        clean[key] = int(value)
    steps = [clean[k] for k in ("sla_amber_pct", "sla_red_pct", "sla_hop_pct", "sla_director_pct")]
    given = [s for s in steps if s is not None]
    if given != sorted(given):
        raise invalid(
            "sla_order",
            "Stage overrun thresholds must rise: amber, red, Head of Processing, Super Admin.",
        )
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    before = processing_sla.rules_of(org.settings)
    org.settings = processing_sla.with_rules(org.settings, clean)
    changed = {k: [before[k], clean[k]] for k in clean if before[k] != clean[k]}
    if changed:
        add_audit_log(
            session,
            organization_id=org.id,
            actor_user_id=current.user.id,
            entity_type="organization",
            entity_id=org.id,
            action="alert_rules_saved",
            changes=changed,
            request=request,
        )
    await session.commit()
    return clean


# --- Working out the alerts ------------------------------------------------------------------


@dataclass
class Want:
    """An alert that should exist now."""

    key: str
    file: ProcessingFile
    recipient: uuid.UUID
    phase: str
    level: str
    step: int
    title: str
    body: str
    tab: str | None = None


@dataclass
class Evaluated:
    """What a run did."""

    raised: list[Alert] = field(default_factory=list)
    cancelled: int = 0
    files: int = 0


def _days(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


def _due_text(days_left: int) -> str:
    if days_left < 0:
        return f"overdue by {_days(-days_left)}"
    return "due today" if days_left == 0 else f"due in {_days(days_left)}"


class _People:
    """Heads of Processing per office and the Super Admins, looked up once per run."""

    def __init__(self, session: AsyncSession, organization_id: uuid.UUID) -> None:
        self.session, self.organization_id = session, organization_id
        self._heads: dict[uuid.UUID | None, list[uuid.UUID]] = {}
        self._admins: list[uuid.UUID] | None = None
        self._finance: list[uuid.UUID] | None = None

    async def heads(self, office_id: uuid.UUID | None) -> list[uuid.UUID]:
        if office_id not in self._heads:
            self._heads[office_id] = await heads_of_processing(
                self.session, self.organization_id, office_id
            )
        return self._heads[office_id]

    async def super_admins(self) -> list[uuid.UUID]:
        if self._admins is None:
            role_ids = select(Role.id).where(
                Role.organization_id == self.organization_id, Role.key == "super_admin"
            )
            self._admins = list(
                (
                    await self.session.scalars(
                        select(User.id).where(
                            User.organization_id == self.organization_id,
                            User.status == "active",
                            User.archived_at.is_(None),
                            or_(User.role_id.in_(role_ids), User.second_role_id.in_(role_ids)),
                        )
                    )
                ).all()
            )
        return self._admins

    async def finance(self) -> list[uuid.UUID]:
        """Active users with the Finance role (first or second role)."""
        if self._finance is None:
            role_ids = select(Role.id).where(
                Role.organization_id == self.organization_id, Role.key == "finance"
            )
            self._finance = list(
                (
                    await self.session.scalars(
                        select(User.id).where(
                            User.organization_id == self.organization_id,
                            User.status == "active",
                            User.archived_at.is_(None),
                            or_(User.role_id.in_(role_ids), User.second_role_id.in_(role_ids)),
                        )
                    )
                ).all()
            )
        return self._finance

    async def case_manager(self, file: ProcessingFile) -> list[uuid.UUID]:
        """The case manager, or the Head(s) of Processing when the file has none."""
        if file.case_manager_user_id:
            return [file.case_manager_user_id]
        return await self.heads(file.office_id)


async def _wanted(
    session: AsyncSession,
    org: Organization,
    files: list[ProcessingFile],
    now: datetime,
) -> list[Want]:
    rules = processing_sla.rules_of(org.settings)
    today = local_date(now)
    people = _People(session, org.id)
    wants: list[Want] = []

    def add(
        file: ProcessingFile,
        recipients: list[uuid.UUID],
        key: str,
        phase: str,
        level: str,
        step: int,
        title: str,
        body: str,
        tab: str | None = None,
    ) -> None:
        for person in dict.fromkeys(recipients):
            wants.append(
                Want(
                    f"{key}:{person}",
                    file,
                    person,
                    phase,
                    level,
                    step,
                    title,
                    f"{file.file_number} · {file.client_name} · {body}",
                    tab,
                )
            )

    ids = [f.id for f in files]
    by_id = {f.id: f for f in files}

    # Stage overrun ------------------------------------------------------------------------
    for file in files:
        clock = processing_sla.clock(file, now, rules)
        if clock.percent is None or clock.level == "paused":
            continue
        stage = file.current_stage.name if file.current_stage else "Stage"
        base = f"sla:{file.id}:{int(file.stage_entered_at.timestamp())}"
        body = f"{stage}: {_days(clock.days_used)} of {_days(clock.expected_days or 0)}"
        red, amber = rules["sla_red_pct"], rules["sla_amber_pct"]
        if red is not None and clock.percent >= red:
            add(
                file,
                await people.case_manager(file),
                f"{base}:red",
                "sla_red",
                "red",
                0,
                f"Stage overdue ({clock.percent}%)",
                body,
            )
        elif amber is not None and clock.percent >= amber:
            add(
                file,
                await people.case_manager(file),
                f"{base}:amber",
                "sla_amber",
                "amber",
                0,
                f"Stage at {clock.percent}% of its time",
                body,
            )
        hop = rules["sla_hop_pct"]
        if hop is not None and clock.percent >= hop:
            who = f" · case manager {file.case_manager.full_name}" if file.case_manager else ""
            add(
                file,
                await people.heads(file.office_id),
                f"{base}:hop",
                "sla_hop",
                "red",
                1,
                f"Escalated: stage overdue ({clock.percent}%)",
                body + who,
            )
        top = rules["sla_director_pct"]
        if top is not None and clock.percent >= top:
            add(
                file,
                await people.super_admins(),
                f"{base}:director",
                "sla_director",
                "red",
                2,
                f"Escalated to Super Admin: stage overdue ({clock.percent}%)",
                body,
            )

    if not ids:
        return wants

    # Documents ----------------------------------------------------------------------------
    rows = (
        await session.execute(
            select(FileDocument, Applicant.full_name, Applicant.is_included)
            .outerjoin(Applicant, Applicant.id == FileDocument.applicant_id)
            .where(FileDocument.file_id.in_(ids), FileDocument.deleted_at.is_(None))
            .order_by(FileDocument.created_at)
        )
    ).all()
    missing: dict[uuid.UUID, list[FileDocument]] = defaultdict(list)
    for doc, owner, included in rows:
        if included is False:
            continue
        file = by_id[doc.file_id]
        if doc.is_required and doc.status in processing_checklist.MISSING:
            missing[file.id].append(doc)
        if doc.expires_on is None or doc.status == "not_applicable":
            continue
        left = (doc.expires_on - today).days
        whose = f" ({owner})" if owner else ""
        base = f"exp:{doc.id}:{doc.expires_on.isoformat()}"
        first, second = rules["doc_expiring_first_days"], rules["doc_expiring_second_days"]
        if left < 0:
            add(
                file,
                await people.case_manager(file),
                f"{base}:expired",
                "doc_expired",
                "red",
                0,
                f"{doc.name} has expired",
                f"expired {doc.expires_on:%d %b %Y}{whose}",
            )
            if rules["doc_expired_hop"] and doc.status != "submitted":
                add(
                    file,
                    await people.heads(file.office_id),
                    f"{base}:hop",
                    "doc_expired_hop",
                    "red",
                    1,
                    f"Escalated: {doc.name} has expired",
                    f"expired {doc.expires_on:%d %b %Y}{whose}",
                )
        elif second is not None and left <= second:
            add(
                file,
                await people.case_manager(file),
                f"{base}:second",
                "doc_expiring",
                "red",
                0,
                f"{doc.name} expires in {_days(left)}",
                f"{doc.expires_on:%d %b %Y}{whose}",
            )
        elif first is not None and left <= first:
            add(
                file,
                await people.case_manager(file),
                f"{base}:first",
                "doc_expiring",
                "amber",
                0,
                f"{doc.name} expires in {_days(left)}",
                f"{doc.expires_on:%d %b %Y}{whose}",
            )

    for file_id, docs in missing.items():
        file = by_id[file_id]
        for limit_key, phase, step, recipients in (
            ("docs_missing_cm_days", "docs_missing", 0, await people.case_manager(file)),
            (
                "docs_missing_sales_days",
                "docs_missing_sales",
                1,
                [file.sales_owner_user_id] if file.sales_owner_user_id else [],
            ),
        ):
            limit = rules[limit_key]
            if limit is None or not recipients:
                continue
            late = [d for d in docs if (now - d.created_at).days >= limit]
            if not late:
                continue
            names = ", ".join(d.name for d in late[:4]) + (" …" if len(late) > 4 else "")
            prefix = "Escalated: " if step else ""
            add(
                file,
                recipients,
                f"docs:{file.id}:{phase}:{late[0].id}",
                phase,
                "amber" if step == 0 else "red",
                step,
                f"{prefix}{len(late)} required document{'s' if len(late) != 1 else ''} missing "
                f"for {_days(limit)}+",
                names,
            )

    # Authority queries (RFEs) -------------------------------------------------------------
    queries = (
        await session.scalars(
            select(AuthorityQuery).where(
                AuthorityQuery.file_id.in_(ids),
                AuthorityQuery.deleted_at.is_(None),
                AuthorityQuery.responded_on.is_(None),
            )
        )
    ).all()
    for query in queries:
        file = by_id[query.file_id]
        base = f"rfe:{query.id}"
        text = query.description[:120]
        add(
            file,
            await people.case_manager(file),
            f"{base}:new",
            "rfe_new",
            "info",
            0,
            "Authority query logged",
            text,
        )
        if query.response_due_on is None:
            continue
        left = (query.response_due_on - today).days
        first, second, hop = (
            rules["rfe_first_days"],
            rules["rfe_second_days"],
            rules["rfe_hop_days"],
        )
        if second is not None and left <= second:
            add(
                file,
                await people.case_manager(file),
                f"{base}:second",
                "rfe_due",
                "red",
                0,
                f"Authority query {_due_text(left)}",
                text,
            )
        elif first is not None and left <= first:
            add(
                file,
                await people.case_manager(file),
                f"{base}:first",
                "rfe_due",
                "amber",
                0,
                f"Authority query {_due_text(left)}",
                text,
            )
        if hop is not None and left <= hop:
            add(
                file,
                await people.heads(file.office_id),
                f"{base}:hop",
                "rfe_hop",
                "red",
                1,
                f"Escalated: authority query {_due_text(left)}, not answered",
                text,
            )

    # Payments (P5) ------------------------------------------------------------------------
    due_alert, hop_days = rules["payment_due_alert"], rules["payment_hop_days"]
    if due_alert or hop_days is not None:
        from app.services import processing_money  # noqa: PLC0415 - avoids an import cycle

        for payment in await processing_money.overdue_charges(session, ids, today):
            file = by_id[payment.file_id]
            assert payment.due_on is not None
            late = (today - payment.due_on).days
            base = f"pay:{payment.id}:{payment.due_on.isoformat()}"
            when = "due today" if late == 0 else f"overdue by {_days(late)}"
            if due_alert:
                sales = [file.sales_owner_user_id] if file.sales_owner_user_id else []
                add(
                    file,
                    [*await people.finance(), *sales],
                    f"{base}:due",
                    "payment_due",
                    "amber",
                    0,
                    f"Payment {when}: {payment.label}",
                    f"due {payment.due_on:%d %b %Y}",
                    "payments",
                )
            if hop_days is not None and late >= hop_days:
                add(
                    file,
                    await people.heads(file.office_id),
                    f"{base}:hop",
                    "payment_hop",
                    "red",
                    1,
                    f"Escalated: payment overdue by {_days(late)}",
                    f"{payment.label} · due {payment.due_on:%d %b %Y}",
                    "payments",
                )

    # No activity --------------------------------------------------------------------------
    last = dict(
        (
            await session.execute(
                select(FileActivity.file_id, func.max(FileActivity.occurred_at))
                .where(FileActivity.file_id.in_(ids))
                .group_by(FileActivity.file_id)
            )
        ).all()
    )
    for file in files:
        if file.paused_at is not None:
            continue
        seen = max(last.get(file.id) or file.opened_at, file.opened_at)
        idle = (now - seen).days
        stamp = local_date(seen).isoformat()
        cm, hop = rules["idle_cm_days"], rules["idle_hop_days"]
        if cm is not None and idle >= cm:
            add(
                file,
                await people.case_manager(file),
                f"idle:{file.id}:{stamp}:cm",
                "idle",
                "amber",
                0,
                f"No activity for {_days(idle)}",
                "add a note or move the file on",
            )
        if hop is not None and idle >= hop:
            add(
                file,
                await people.heads(file.office_id),
                f"idle:{file.id}:{stamp}:hop",
                "idle_hop",
                "red",
                1,
                f"Escalated: no activity for {_days(idle)}",
                "the case manager hasn't updated the file",
            )
    return wants


async def evaluate(
    session: AsyncSession,
    org: Organization,
    now: datetime,
    file_ids: list[uuid.UUID] | None = None,
) -> Evaluated:
    """Raise, re-raise and cancel processing alerts for the organisation (or some files)."""
    query = select(ProcessingFile).where(
        ProcessingFile.organization_id == org.id, ProcessingFile.status.not_in(CLOSED)
    )
    if file_ids is not None:
        query = query.where(ProcessingFile.id.in_(file_ids))
    files = list((await session.scalars(query)).unique().all())
    wanted = await _wanted(session, org, files, now)
    wanted += await _renewal_wants(session, org, now, file_ids)
    wants = {w.key: w for w in wanted}

    scope = [Alert.organization_id == org.id, Alert.source == SOURCE]
    if file_ids is not None:
        scope.append(Alert.subject_id.in_(file_ids))
    existing = {
        a.alert_key: a
        for a in (
            await session.scalars(
                select(Alert).where(
                    *scope,
                    or_(
                        Alert.alert_key.in_(list(wants)) if wants else false(),
                        and_(Alert.cancelled_at.is_(None), Alert.acknowledged_at.is_(None)),
                    ),
                )
            )
        ).all()
    }
    result = Evaluated(files=len(files))
    today = local_date(now)
    for key, want in wants.items():
        alert = existing.get(key)
        if alert is None:
            alert = Alert(
                organization_id=org.id,
                source=SOURCE,
                subject_type=SUBJECT,
                subject_id=want.file.id,
                alert_key=key,
                phase=want.phase,
                fire_on=today,
                link=f"/processing/files/{want.file.id}" + (f"?tab={want.tab}" if want.tab else ""),
            )
            session.add(alert)
        elif alert.cancelled_at is None:
            alert.title, alert.body = want.title, want.body  # keep the numbers current
            continue
        else:  # cleared earlier and true again: show it again
            alert.cancelled_at = alert.acknowledged_at = alert.snoozed_until = None
        alert.level, alert.escalation_step, alert.title, alert.body = (
            want.level,
            want.step,
            want.title,
            want.body,
        )
        alert.recipient_user_id, alert.released_at = want.recipient, now
        result.raised.append(alert)
    for key, alert in existing.items():
        if key not in wants and alert.cancelled_at is None and alert.acknowledged_at is None:
            alert.cancelled_at = now
            result.cancelled += 1
    await session.flush()
    return result


async def renewal_due(
    session: AsyncSession,
    organization_id: uuid.UUID,
    today: Any,
    days: int,
    file_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, list[Applicant]]:
    """Applicants (by file) whose "Valid until" is within ``days`` or past.

    Only files that can be renewed and have no renewal file open yet.
    """
    renewed = (
        select(ProcessingFile.renewal_of_file_id)
        .where(
            ProcessingFile.renewal_of_file_id.is_not(None),
            ProcessingFile.status.not_in(NOT_RENEWABLE),
        )
        .scalar_subquery()
    )
    query = (
        select(Applicant)
        .join(ProcessingFile, ProcessingFile.id == Applicant.file_id)
        .where(
            ProcessingFile.organization_id == organization_id,
            ProcessingFile.status.not_in(NOT_RENEWABLE),
            ProcessingFile.id.not_in(renewed),
            Applicant.is_included.is_(True),
            Applicant.valid_until.is_not(None),
            Applicant.valid_until <= today + timedelta(days=days),
        )
        .order_by(Applicant.valid_until, Applicant.sort_order)
    )
    if file_ids is not None:
        query = query.where(ProcessingFile.id.in_(file_ids))
    due: dict[uuid.UUID, list[Applicant]] = defaultdict(list)
    for applicant in (await session.scalars(query)).all():
        due[applicant.file_id].append(applicant)
    return due


async def _renewal_wants(
    session: AsyncSession,
    org: Organization,
    now: datetime,
    file_ids: list[uuid.UUID] | None,
) -> list[Want]:
    """Renewal reminders (90/60/30 days) for files not yet renewed."""
    today = local_date(now)
    due = await renewal_due(session, org.id, today, RENEWAL_DAYS[0], file_ids)
    if not due:
        return []
    files = {
        f.id: f
        for f in (
            await session.scalars(select(ProcessingFile).where(ProcessingFile.id.in_(list(due))))
        )
        .unique()
        .all()
    }
    people = _People(session, org.id)
    wants: list[Want] = []
    for file_id, applicants in due.items():
        file = files[file_id]
        first = applicants[0].valid_until
        assert first is not None  # noqa: S101 - filtered in the query
        days_left = (first - today).days
        step = next(d for d in reversed(RENEWAL_DAYS) if days_left <= d)
        names = ", ".join(f"{a.full_name} ({a.valid_until:%d %b %Y})" for a in applicants[:4]) + (
            f" and {len(applicants) - 4} more" if len(applicants) > 4 else ""
        )
        when = f"expired {_days(-days_left)} ago" if days_left < 0 else _due_text(days_left)
        body = f"{file.file_number} · {file.client_name} · valid until: {names}"
        base = f"renewal:{file.id}:{first.isoformat()}"
        recipients = await people.case_manager(file)
        if file.sales_owner_user_id:
            recipients = [*recipients, file.sales_owner_user_id]
        level = "red" if step == RENEWAL_DAYS[-1] else "amber"
        for person in dict.fromkeys(recipients):
            wants.append(
                Want(
                    f"{base}:{step}:{person}",
                    file,
                    person,
                    "renewal",
                    level,
                    0,
                    f"Renewal {when}",
                    body,
                    "applicants",
                )
            )
        if step == RENEWAL_DAYS[-1]:
            for person in dict.fromkeys(await people.heads(file.office_id)):
                wants.append(
                    Want(
                        f"{base}:hop:{person}",
                        file,
                        person,
                        "renewal_hop",
                        "red",
                        1,
                        f"Escalated: renewal {when}, no renewal file",
                        body,
                        "applicants",
                    )
                )
    return wants


# --- Delivery (email and phones) -------------------------------------------------------------


async def deliver(session: AsyncSession, alerts: list[Alert]) -> dict[str, int]:
    """Email and push newly raised alerts to people who switched those on."""
    if not alerts:
        return {"emails": 0, "pushes": 0}
    by_person: dict[uuid.UUID, list[Alert]] = defaultdict(list)
    for alert in alerts:
        if alert.recipient_user_id:
            by_person[alert.recipient_user_id].append(alert)
    users = {
        u.id: u
        for u in (await session.scalars(select(User).where(User.id.in_(list(by_person))))).all()
    }
    emails = pushes = 0
    sender = get_settings().alert_email_from or get_settings().partner_email_from
    pusher = push_module.get_push()
    subscriptions: dict[uuid.UUID, list[PushSubscription]] = defaultdict(list)
    if pusher is not None:
        for sub in (
            await session.scalars(
                select(PushSubscription).where(PushSubscription.user_id.in_(list(by_person)))
            )
        ).all():
            subscriptions[sub.user_id].append(sub)
    for person, mine in by_person.items():
        user = users.get(person)
        if user is None or user.status != "active":
            continue
        if user.alert_email and user.email and email_configured():
            try:
                await get_email().send(_email(user, mine, sender))
                emails += 1
            except Exception as exc:  # noqa: BLE001 - an email failure never stops the job
                log.warning("Alert email to user %s failed: %s", person, exc)
        if pusher is not None and "processing" not in (user.push_muted or []):
            pushes += await bell_push.send_all(
                session, pusher, subscriptions.get(person, []), _push_batch(mine)
            )
    await session.flush()
    return {"emails": emails, "pushes": pushes}


def _push_batch(alerts: list[Alert]) -> list[dict[str, str]]:
    """Up to five messages per person per run; beyond that one summary."""
    ordered = sorted(alerts, key=lambda a: {"red": 0, "amber": 1}.get(a.level or "", 2))
    messages = [
        {
            "title": a.title or "Alert",
            "body": a.body or "",
            "url": a.link or "/tasks",
            "tag": str(a.id),
        }
        for a in ordered[:MAX_PUSH_PER_RUN]
    ]
    if len(ordered) > MAX_PUSH_PER_RUN:
        rest = len(ordered) - MAX_PUSH_PER_RUN
        messages.append(
            {
                "title": f"{rest} more alert{'s' if rest != 1 else ''}",
                "body": "Open My Tasks & Alerts",
                "url": "/tasks",
                "tag": "more",
            }
        )
    return messages


def _email(user: User, alerts: list[Alert], sender: str) -> Message:
    count = len(alerts)
    subject = alerts[0].title if count == 1 else f"{count} new processing alerts"
    lines = [
        f"- {a.title}: {a.body} ({partner_email.web_link(a.link or '/tasks')})" for a in alerts
    ]
    items = "".join(
        f'<li><a href="{escape(partner_email.web_link(a.link or "/tasks"))}"><strong>'
        f"{escape(a.title or '')}</strong></a><br>{escape(a.body or '')}</li>"
        for a in alerts
    )
    return Message(
        to=user.email or "",
        subject=f"TEG CRM: {subject}",
        text=f"Hello {user.full_name},\n\n"
        + "\n".join(lines)
        + f"\n\nAll your alerts: {partner_email.web_link('/tasks')}\n",
        html=f"<p>Hello {escape(user.full_name)},</p><ul>{items}</ul>"
        f'<p><a href="{escape(partner_email.web_link("/tasks"))}">All your alerts</a></p>'
        '<p style="color:#777;font-size:12px">You get these because alert emails are on in '
        "your TEG CRM account.</p>",
        sender=sender,
    )


# --- The job ---------------------------------------------------------------------------------


async def run_job(session: AsyncSession) -> dict[str, Any]:
    """The hourly job: every organisation's processing alerts, then delivery."""
    results: dict[str, Any] = {}
    for org in (await session.scalars(select(Organization))).all():
        run = JobRun(organization_id=org.id, job_name="processing_alerts", status="running")
        session.add(run)
        await session.flush()
        try:
            done = await evaluate(session, org, now_utc())
            sent = await deliver(session, done.raised)
            run.status, run.items_processed = "succeeded", len(done.raised)
            run.meta = {"raised": len(done.raised), "cancelled": done.cancelled, **sent}
        except Exception as exc:  # recorded, then re-raised so the job shows as failed
            run.status, run.error = "failed", str(exc)[:500]
            run.finished_at = now_utc()
            await session.commit()
            raise
        run.finished_at = now_utc()
        await session.commit()
        results[org.slug] = run.meta
    return results


async def refresh_file(session: AsyncSession, file: ProcessingFile) -> None:
    """Re-work one file's alerts at once (after an RFE change) and deliver new ones."""
    org = await session.get(Organization, file.organization_id)
    if org is None:
        return
    done = await evaluate(session, org, now_utc(), [file.id])
    await deliver(session, done.raised)


# --- My alerts -------------------------------------------------------------------------------


def _mine(current: CurrentUser) -> list[Any]:
    return [
        Alert.organization_id == current.organization_id,
        Alert.source == SOURCE,
        Alert.recipient_user_id == current.user.id,
        Alert.released_at.is_not(None),
        Alert.cancelled_at.is_(None),
        Alert.acknowledged_at.is_(None),
    ]


async def my_alerts(session: AsyncSession, current: CurrentUser) -> list[Alert]:
    """My open processing alerts (snoozed ones too), most serious first."""
    rows = (
        await session.scalars(
            select(Alert).where(*_mine(current)).order_by(Alert.released_at.desc()).limit(200)
        )
    ).all()
    rank = {"red": 0, "amber": 1, "info": 2}
    return sorted(rows, key=lambda a: (rank.get(a.level or "", 3), -a.released_at.timestamp()))  # type: ignore[union-attr]


async def recent_for_bell(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Alert]:
    """Processing alerts raised for me in the bell's window (still open)."""
    return list(
        (
            await session.scalars(
                select(Alert)
                .where(
                    *_mine(current),
                    Alert.released_at >= since,
                    or_(Alert.snoozed_until.is_(None), Alert.snoozed_until <= now_utc()),
                )
                .order_by(Alert.released_at.desc())
                .limit(30)
            )
        ).all()
    )


async def _my_alert(session: AsyncSession, current: CurrentUser, alert_id: uuid.UUID) -> Alert:
    alert = await session.scalar(select(Alert).where(Alert.id == alert_id, *_mine(current)))
    if alert is None:
        raise not_found("Alert")
    return alert


async def acknowledge(
    session: AsyncSession, request: Request, current: CurrentUser, alert_id: uuid.UUID
) -> None:
    """Done with this alert (it comes back only if something new happens)."""
    alert = await _my_alert(session, current, alert_id)
    alert.acknowledged_at = now_utc()
    _audit(session, request, current, alert, "alert_acknowledged", {"alert": alert.title})
    await session.commit()


async def snooze(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    alert_id: uuid.UUID,
    until: datetime,
    reason: str,
) -> None:
    """Hide the alert until ``until`` (up to the rule's maximum days), with a reason."""
    alert = await _my_alert(session, current, alert_id)
    org = await session.get(Organization, current.organization_id)
    rules = processing_sla.rules_of(org.settings if org else None)
    limit = rules["snooze_max_days"] or 3
    now = now_utc()
    reason = (reason or "").strip()
    if not reason:
        raise invalid("snooze_reason", "Give a reason for snoozing.")
    if until <= now:
        raise invalid("snooze_past", "Choose a time in the future.")
    if until > now + timedelta(days=limit, minutes=5):
        raise invalid("snooze_too_long", f"An alert can be snoozed for up to {_days(limit)}.")
    alert.snoozed_until, alert.snooze_reason = until, reason
    if alert.subject_id:
        session.add(
            FileActivity(
                file_id=alert.subject_id,
                user_id=current.user.id,
                type="alert_snoozed",
                body=reason,
                meta={"alert": alert.title, "until": until.isoformat()},
            )
        )
    _audit(
        session,
        request,
        current,
        alert,
        "alert_snoozed",
        {"alert": alert.title, "until": until.isoformat(), "reason": reason},
    )
    await session.commit()


def _audit(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    alert: Alert,
    action: str,
    changes: dict[str, Any],
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=alert.subject_id,
        action=action,
        changes=changes,
        request=request,
    )


# --- At Risk ---------------------------------------------------------------------------------


@dataclass
class Risk:
    """A file at risk and why."""

    file: ProcessingFile
    level: str
    reasons: list[tuple[str, str]]
    """(level, text), most serious first."""


async def at_risk(session: AsyncSession, current: CurrentUser) -> list[Risk]:
    """Open files with a red or amber stage clock or an open alert, most serious first."""
    now = now_utc()
    org = await session.get(Organization, current.organization_id)
    rules = processing_sla.rules_of(org.settings if org else None)
    files = (
        (
            await session.scalars(
                select(ProcessingFile).where(
                    ProcessingFile.organization_id == current.organization_id,
                    ProcessingFile.status.not_in(CLOSED),
                )
            )
        )
        .unique()
        .all()
    )
    alerts = (
        await session.scalars(
            select(Alert).where(
                Alert.organization_id == current.organization_id,
                Alert.source == SOURCE,
                Alert.released_at.is_not(None),
                Alert.cancelled_at.is_(None),
                Alert.acknowledged_at.is_(None),
                Alert.level.in_(("amber", "red")),
            )
        )
    ).all()
    by_file: dict[uuid.UUID, dict[str, str]] = defaultdict(dict)
    for alert in alerts:
        if alert.subject_id is None or not alert.alert_key:
            continue
        what = ":".join(alert.alert_key.split(":")[:-2])  # one line per subject and threshold
        text = (
            (alert.title or "")
            .removeprefix("Escalated to Super Admin: ")
            .removeprefix("Escalated: ")
        )
        if alert.phase.startswith("sla"):
            continue  # the clock line covers it
        seen = by_file[alert.subject_id]
        if what not in seen or alert.level == "red":
            seen[what] = f"{alert.level}|{text[:1].upper()}{text[1:]}"
    risks: list[Risk] = []
    for file in files:
        reasons: list[tuple[str, str]] = []
        clock = processing_sla.clock(file, now, rules)
        if clock.level in ("amber", "red"):
            stage = file.current_stage.name if file.current_stage else "Stage"
            reasons.append(
                (
                    clock.level,
                    f"{stage} at {clock.percent}% of its time "
                    f"({_days(clock.days_used)} of {_days(clock.expected_days or 0)})",
                )
            )
        for value in by_file.get(file.id, {}).values():
            level, text = value.split("|", 1)
            reasons.append((level, text))
        if not reasons:
            continue
        reasons = list(dict.fromkeys(reasons))
        reasons.sort(key=lambda r: r[0] != "red")
        risks.append(Risk(file, "red" if any(r[0] == "red" for r in reasons) else "amber", reasons))
    risks.sort(key=lambda r: (r.level != "red", -len(r.reasons), r.file.file_number))
    return risks


# --- Alert delivery settings (per user) ------------------------------------------------------


async def save_subscription(
    session: AsyncSession,
    current: CurrentUser,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str | None,
) -> None:
    """Remember this browser for alerts (a browser re-subscribing moves to the new user)."""
    if not push_module.push_available():
        raise invalid("push_not_set_up", "Phone notifications aren't set up on the server yet.")
    sub = await session.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == endpoint)
    )
    if sub is None:
        sub = PushSubscription(endpoint=endpoint, user_id=current.user.id, p256dh=p256dh, auth=auth)
        session.add(sub)
    sub.user_id, sub.p256dh, sub.auth = current.user.id, p256dh, auth
    sub.user_agent = (user_agent or "")[:300] or None
    await session.commit()


async def remove_subscription(session: AsyncSession, current: CurrentUser, endpoint: str) -> None:
    """Stop alerts on this browser."""
    sub = await session.scalar(
        select(PushSubscription).where(
            PushSubscription.endpoint == endpoint, PushSubscription.user_id == current.user.id
        )
    )
    if sub is not None:
        await session.delete(sub)
        await session.commit()


async def subscription_count(session: AsyncSession, current: CurrentUser) -> int:
    """How many browsers get my alerts."""
    return int(
        await session.scalar(
            select(func.count()).where(PushSubscription.user_id == current.user.id)
        )
        or 0
    )


async def test_push(session: AsyncSession, current: CurrentUser) -> int:
    """Send a test notification to my browsers; returns how many got it."""
    pusher = push_module.get_push()
    if pusher is None:
        raise invalid("push_not_set_up", "Phone notifications aren't set up on the server yet.")
    sent = 0
    for sub in (
        await session.scalars(
            select(PushSubscription).where(PushSubscription.user_id == current.user.id)
        )
    ).all():
        try:
            await pusher.send(
                push_module.Target(sub.endpoint, sub.p256dh, sub.auth),
                {
                    "title": "TEG CRM",
                    "body": "Alerts will appear like this.",
                    "url": "/tasks",
                    "tag": "test",
                },
            )
            sent += 1
        except push_module.PushGone:
            await session.delete(sub)
    await session.commit()
    if not sent:
        raise invalid("no_subscription", "This account has no browser set up for notifications.")
    return sent
