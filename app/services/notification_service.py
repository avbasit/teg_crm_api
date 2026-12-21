"""The notification bell (decision 6 Dec 2026).

Built from records the CRM already keeps, so no event can be missed and nothing
else has to change when leads arrive:

- **assigned:** a lead assigned to you (round-robin, by a manager, or in bulk);
- **duplicate:** a repeat enquiry routed back to you because the person was yours;
- **task:** one of your open tasks has reached its due time (due now, or overdue);
- **unassigned:** for people who can see the Unassigned list, a lead waiting there;
- **compliance:** a Business Formation renewal / CT / VAT reminder released for you
  (renewal, CT and VAT tasks don't also raise a "task due" item);
- **b2b:** for B2B staff, a signed agreement or Annex 1 amendment to review, a duplicate
  claim to decide, or a document a partner uploaded;
- **processing:** a processing file you were named on (case manager or support staff), a
  stage rule that notifies you, a file task given to you, and file tasks that are due.

Only the last 7 days count, so imported Jaldi history doesn't flood anyone. Each user's
read state is ``users.notification_state`` = ``{"read_at": iso, "read": [keys]}``:
everything up to ``read_at`` is read, plus the items opened one by one since.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import any_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.leads import Campaign, Lead, LeadAssignment, Task
from app.models.processing import FileActivity, ProcessingFile
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.lead_service import partner_filter

Kind = Literal["assigned", "duplicate", "task", "unassigned", "compliance", "b2b", "processing"]
WINDOW = timedelta(days=7)
LIMIT = 30
MAX_READ_KEYS = 300
DUE_NOW = timedelta(minutes=60)  # a task is "due now" for its first hour, then "overdue"
NOTIFIED_REASONS = ("round_robin", "manual", "bulk", "duplicate_routing")
TASK_LABELS = {
    "call_back": "Call back",
    "send_email": "Send email",
    "send_whatsapp": "Send WhatsApp",
    "send_text": "Send text",
    "meeting": "Meeting",
}


@dataclass
class Item:
    """One line in the bell."""

    key: str
    kind: Kind
    title: str
    body: str
    at: datetime
    lead_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    unread: bool = True
    link: str | None = None


def _read_state(current: CurrentUser) -> tuple[datetime | None, set[str]]:
    state: dict[str, Any] = current.user.notification_state or {}
    read_at = state.get("read_at")
    return (datetime.fromisoformat(read_at) if read_at else None), set(state.get("read") or [])


def _lead_line(name: str | None, campaign: str | None) -> str:
    return " · ".join(part for part in (name or "Unnamed lead", campaign) if part)


async def feed(session: AsyncSession, current: CurrentUser) -> tuple[int, list[Item]]:
    """Unread count and the latest items, newest first."""
    now = now_utc()
    since = now - WINDOW
    user_id = current.user.id
    items: list[Item] = []

    assignments = await session.execute(
        select(
            LeadAssignment.id,
            LeadAssignment.reason,
            LeadAssignment.created_at,
            Lead.id,
            Lead.full_name,
            Campaign.name,
        )
        .join(Lead, Lead.id == LeadAssignment.lead_id)
        .outerjoin(Campaign, Campaign.id == Lead.campaign_id)
        .where(
            LeadAssignment.to_user_id == user_id,
            LeadAssignment.created_at >= since,
            LeadAssignment.reason.in_(NOTIFIED_REASONS),
            LeadAssignment.assigned_by_user_id.is_distinct_from(user_id),  # not when you take one
            Lead.deleted_at.is_(None),
        )
        .order_by(LeadAssignment.created_at.desc())
        .limit(LIMIT)
    )
    for row_id, reason, at, lead_id, name, campaign in assignments.all():
        duplicate = reason == "duplicate_routing"
        items.append(
            Item(
                key=f"a:{row_id}",
                kind="duplicate" if duplicate else "assigned",
                title="Duplicate lead came back to you"
                if duplicate
                else "New lead assigned to you",
                body=_lead_line(name, campaign),
                at=at,
                lead_id=lead_id,
            )
        )

    tasks = await session.execute(
        select(Task.id, Task.type, Task.due_at, Lead.id, Lead.full_name)
        .join(Lead, Lead.id == Task.lead_id)
        .where(
            Task.assigned_to_user_id == user_id,
            Task.completed_at.is_(None),
            Task.type.not_in(("renewal", "ct_filing", "vat_filing")),  # shown as compliance
            Task.due_at >= since,
            Task.due_at <= now,
            Lead.deleted_at.is_(None),
        )
        .order_by(Task.due_at.desc())
        .limit(LIMIT)
    )
    for task_id, task_type, due_at, lead_id, name in tasks.all():
        overdue = now - due_at > DUE_NOW
        items.append(
            Item(
                key=f"t:{task_id}",
                kind="task",
                title="Task overdue" if overdue else "Task due now",
                body=f"{TASK_LABELS.get(str(task_type), 'Task')} · {name or 'Unnamed lead'}",
                at=due_at,
                lead_id=lead_id,
                task_id=task_id,
            )
        )

    if current.can("leads.unassigned", "view"):
        waiting = await session.execute(
            select(Lead.id, Lead.full_name, Lead.created_at, Campaign.name)
            .outerjoin(Campaign, Campaign.id == Lead.campaign_id)
            .where(
                Lead.organization_id == current.organization_id,
                Lead.owner_user_id.is_(None),
                Lead.deleted_at.is_(None),
                Lead.created_at >= since,
                *partner_filter(current),
            )
            .order_by(Lead.created_at.desc())
            .limit(LIMIT)
        )
        for lead_id, name, at, campaign in waiting.all():
            items.append(
                Item(
                    key=f"u:{lead_id}",
                    kind="unassigned",
                    title="Lead waiting in Unassigned",
                    body=_lead_line(name, campaign),
                    at=at,
                    lead_id=lead_id,
                )
            )

    if current.can("business_formation", "view"):
        from app.services import compliance_service  # noqa: PLC0415 - avoids an import cycle

        today = now.date()
        for row in await compliance_service.visible_reminders(
            session, current, pending_only=False, since=since
        ):
            days = (row.event.due_date - today).days
            when = "overdue" if days < 0 else "due today" if days == 0 else f"due in {days} days"
            items.append(
                Item(
                    key=f"c:{row.reminder.id}",
                    kind="compliance",
                    title=(
                        f"Escalated: {compliance_service.LABEL[row.event.kind]} {when}"
                        if row.reminder.phase == "escalated"
                        else f"{compliance_service.LABEL[row.event.kind]} {when}"
                    ),
                    body=f"{row.entity.company_name} · {row.lead.full_name}"
                    + (
                        f" · owner {row.lead.owner.full_name}"
                        if row.reminder.phase == "escalated" and row.lead.owner
                        else ""
                    ),
                    at=row.reminder.released_at or now,
                    lead_id=row.lead.id,
                )
            )

    items += await _b2b_items(session, current, since)
    items += await _processing_items(session, current, since)

    read_at, read_keys = _read_state(current)
    for item in items:
        item.unread = (read_at is None or item.at > read_at) and item.key not in read_keys
    items.sort(key=lambda i: i.at, reverse=True)
    return sum(1 for i in items if i.unread), items[:LIMIT]


async def mark_read(session: AsyncSession, current: CurrentUser, keys: list[str] | None) -> None:
    """Mark some items read (opened), or everything up to now when no keys are given."""
    read_at, read_keys = _read_state(current)
    if not keys:
        state: dict[str, Any] = {"read_at": now_utc().isoformat(), "read": []}
    else:
        merged = list(dict.fromkeys([*keys, *read_keys]))[:MAX_READ_KEYS]
        state = {"read_at": read_at.isoformat() if read_at else None, "read": merged}
    current.user.notification_state = state
    await session.commit()


async def _b2b_items(session: AsyncSession, current: CurrentUser, since: datetime) -> list[Item]:
    """B2B work waiting for staff with the matching rights (last 7 days)."""
    from app.models.partners import (
        AgreementAnnex,
        Partner,
        PartnerAgreement,
        PartnerClientRegistration,
        PartnerDocumentRequest,
        PartnerEngagement,
    )

    items: list[Item] = []
    org = current.organization_id
    if current.can("b2b.applications", "view"):
        rows = await session.execute(
            select(
                PartnerAgreement.id,
                PartnerAgreement.reference,
                PartnerAgreement.updated_at,
                Partner.legal_name,
            )
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                Partner.organization_id == org,
                PartnerAgreement.status == "under_review",
                PartnerAgreement.updated_at >= since,
            )
        )
        for agreement_id, reference, at, name in rows.all():
            items.append(
                Item(
                    key=f"b:ag:{agreement_id}:{at.timestamp():.0f}",
                    kind="b2b",
                    title="Signed agreement to review",
                    body=f"{name or 'Partner'} · {reference}",
                    at=at,
                    link="/b2b/applications",
                )
            )
        rows = await session.execute(
            select(
                AgreementAnnex.id,
                AgreementAnnex.version,
                AgreementAnnex.updated_at,
                PartnerAgreement.reference,
                Partner.legal_name,
            )
            .join(PartnerAgreement, PartnerAgreement.id == AgreementAnnex.agreement_id)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                Partner.organization_id == org,
                AgreementAnnex.version > 1,
                AgreementAnnex.status == "under_review",
                AgreementAnnex.updated_at >= since,
            )
        )
        for annex_id, version, at, reference, name in rows.all():
            items.append(
                Item(
                    key=f"b:ax:{annex_id}:{at.timestamp():.0f}",
                    kind="b2b",
                    title="Signed Annex 1 amendment to review",
                    body=f"{name or 'Partner'} · {reference} · version {version}",
                    at=at,
                    link="/b2b/applications",
                )
            )
    if current.can("b2b.duplicates", "view"):
        rows = await session.execute(
            select(
                PartnerClientRegistration.id,
                PartnerClientRegistration.client_name,
                PartnerClientRegistration.registered_at,
                Partner.legal_name,
            )
            .join(Partner, Partner.id == PartnerClientRegistration.partner_id)
            .where(
                PartnerClientRegistration.organization_id == org,
                PartnerClientRegistration.outcome != "attributed",
                PartnerClientRegistration.resolution.is_(None),
                PartnerClientRegistration.registered_at >= since,
            )
        )
        for claim_id, client, at, name in rows.all():
            items.append(
                Item(
                    key=f"b:cl:{claim_id}",
                    kind="b2b",
                    title="Duplicate claim to decide",
                    body=f"{client} · claimed by {name or 'a partner'}",
                    at=at,
                    link="/b2b/duplicates",
                )
            )
    if current.can("b2b.clients", "view"):
        rows = await session.execute(
            select(
                PartnerDocumentRequest.id,
                PartnerDocumentRequest.title,
                PartnerDocumentRequest.fulfilled_at,
                PartnerDocumentRequest.lead_id,
                Lead.full_name,
            )
            .join(Lead, Lead.id == PartnerDocumentRequest.lead_id)
            .where(
                PartnerDocumentRequest.organization_id == org,
                PartnerDocumentRequest.status == "fulfilled",
                PartnerDocumentRequest.fulfilled_at >= since,
            )
        )
        for request_id, title, at, lead_id, client in rows.all():
            items.append(
                Item(
                    key=f"b:doc:{request_id}",
                    kind="b2b",
                    title="Partner uploaded a document",
                    body=f"{title} · {client}",
                    at=at,
                    lead_id=lead_id,
                )
            )
    return items


async def _processing_items(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Item]:
    """Processing files you were named on, stage-rule notices, and your file tasks due now."""
    items = await _processing_assignments(session, current, since)
    items += await _processing_notices(session, current, since)
    items += await _file_tasks_due(session, current, since)
    items += await _processing_alerts(session, current, since)
    return items


async def _processing_alerts(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Item]:
    """Processing alerts raised for you (stage overrun, documents, RFEs, no activity)."""
    from app.services import processing_alerts

    return [
        Item(
            key=f"pa:{a.id}:{int(a.released_at.timestamp())}",
            kind="processing",
            title=a.title or "Processing alert",
            body=a.body or "",
            at=a.released_at,
            link=a.link,
        )
        for a in await processing_alerts.recent_for_bell(session, current, since)
        if a.released_at is not None
    ]


async def _processing_assignments(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Item]:
    rows = await session.execute(
        select(FileActivity.id, FileActivity.occurred_at, FileActivity.meta, ProcessingFile.id,
               ProcessingFile.file_number, ProcessingFile.client_name)
        .join(ProcessingFile, ProcessingFile.id == FileActivity.file_id)
        .where(
            FileActivity.target_user_id == current.user.id,
            FileActivity.type == "assigned",
            FileActivity.occurred_at >= since,
        )
        .order_by(FileActivity.occurred_at.desc())
        .limit(LIMIT)
    )  # fmt: skip
    return [
        Item(
            key=f"p:{row_id}",
            kind="processing",
            title="Processing file assigned to you"
            if (meta or {}).get("role") == "case_manager"
            else "Added to a processing file as support",
            body=f"{number} · {client}",
            at=at,
            link=f"/processing/files/{file_id}",
        )
        for row_id, at, meta, file_id, number, client in rows.all()
    ]


def _notice_tab(activity_type: str) -> str:
    """The File 360 tab a bell item opens."""
    if activity_type.startswith("kyc_"):
        return "?tab=kyc"
    if activity_type == "note":
        return "?tab=timeline"
    if activity_type == "partner_document_uploaded":
        return "?tab=documents"
    return ""


def _notice_title(activity_type: str, meta: dict[str, Any]) -> str:
    if activity_type == "note":
        return f"{meta.get('by') or 'A colleague'} mentioned you"
    if activity_type == "partner_document_uploaded":
        return f"Partner uploaded: {meta.get('document') or 'a document'}"
    if activity_type == "task_created":
        return f"New task: {meta.get('task') or 'a file task'}"
    if activity_type == "opened":
        return f"New file at {meta.get('stage') or 'its first stage'}"
    who = meta.get("applicant") or "an applicant"
    if activity_type == "kyc_submitted":
        return f"KYC to approve: {who}"
    if activity_type == "kyc_director":
        return f"High-risk applicant to approve: {who}"
    if activity_type == "kyc_returned":
        return f"KYC returned to you: {who}"
    return f"File moved to {meta.get('to') or 'a new stage'}"


async def _processing_notices(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Item]:
    """Stage rules and file tasks that name you (P2)."""
    rows = await session.execute(
        select(FileActivity.id, FileActivity.type, FileActivity.occurred_at, FileActivity.meta,
               ProcessingFile.id, ProcessingFile.file_number, ProcessingFile.client_name)
        .join(ProcessingFile, ProcessingFile.id == FileActivity.file_id)
        .where(
            any_(FileActivity.notified_user_ids) == current.user.id,
            FileActivity.occurred_at >= since,
        )
        .order_by(FileActivity.occurred_at.desc())
        .limit(LIMIT)
    )  # fmt: skip
    items = []
    for row_id, activity_type, at, meta, file_id, number, client in rows.all():
        meta = meta or {}
        task = meta.get("task") if activity_type != "task_created" else None
        parts = (number, client, f"Task: {task}" if task else None)
        items.append(
            Item(
                key=f"pn:{row_id}",
                kind="processing",
                title=_notice_title(activity_type, meta),
                body=" · ".join(part for part in parts if part),
                at=at,
                link=f"/processing/files/{file_id}" + _notice_tab(activity_type),
            )
        )
    return items


async def _file_tasks_due(
    session: AsyncSession, current: CurrentUser, since: datetime
) -> list[Item]:
    """Your open file tasks that fell due in the window."""
    now = now_utc()
    rows = await session.execute(
        select(Task.id, Task.title, Task.due_at, ProcessingFile.id, ProcessingFile.file_number)
        .join(ProcessingFile, ProcessingFile.id == Task.file_id)
        .where(
            Task.assigned_to_user_id == current.user.id,
            Task.completed_at.is_(None),
            Task.due_at >= since,
            Task.due_at <= now,
        )
        .order_by(Task.due_at.desc())
        .limit(LIMIT)
    )
    return [
        Item(
            key=f"pt:{task_id}",
            kind="processing",
            title="File task overdue" if now - due_at > DUE_NOW else "File task due now",
            body=f"{title or 'Task'} · {number}",
            at=due_at,
            task_id=task_id,
            link=f"/processing/files/{file_id}",
        )
        for task_id, title, due_at, file_id, number in rows.all()
    ]
