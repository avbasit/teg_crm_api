"""B2B phase B3: following a partner's client - milestones, shared updates, document requests.

Partner milestones are separate from TEG's own lead statuses. In order:
In communication > Signed > Paid > Process stage 1 ... 8, then an outcome.

* Before Signed a client can only be closed as Not interested or Not eligible.
* At Signed (not yet paid) it can be closed as Not paid.
* From Paid onward Approved, Rejected or Withdrawn can be set at any point (closes it).
* Otherwise milestones move forward one step at a time. A Super Admin may correct a
  milestone to any value (recorded like any other change).

Every change is a timeline entry shared with the partner, restarts the 12-month
protection (``last_activity_at``) and emails the partner unless they switched emails
off for that client. The partner never sees internal notes, calls or staff names.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, invalid, not_found
from app.models.leads import Activity, Lead
from app.models.partners import (
    PartnerClientRegistration,
    PartnerDocument,
    PartnerDocumentRequest,
    PartnerUser,
)
from app.repositories.audit_repository import add_audit_log
from app.services import partner_email, partner_service
from app.services.access import CurrentUser
from app.services.partner_auth_service import PartnerContext
from app.services.partner_service import UploadTicket

STEPS = (
    "in_communication",
    "signed",
    "paid",
    "stage_1",
    "stage_2",
    "stage_3",
    "stage_4",
    "stage_5",
    "stage_6",
    "stage_7",
    "stage_8",
)
OUTCOMES = ("approved", "rejected", "withdrawn", "not_interested", "not_eligible", "not_paid")
ALL = STEPS + OUTCOMES
LABEL = {
    "in_communication": "In communication",
    "signed": "Signed",
    "paid": "Paid",
    **{f"stage_{n}": f"Process stage {n}" for n in range(1, 9)},
    "approved": "Approved",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
    "not_interested": "Not interested",
    "not_eligible": "Not eligible",
    "not_paid": "Not paid",
}
SHARED_TYPES = ("partner_milestone_changed", "partner_update_shared", "partner_document_requested")


def _now() -> datetime:
    return datetime.now(UTC)


def allowed_next(current: str | None) -> list[str]:
    """The milestones that may follow ``current`` (the rules in the module docstring)."""
    if current in OUTCOMES:
        return []
    if current is None:
        return ["in_communication", "not_interested", "not_eligible"]
    if current == "in_communication":
        return ["signed", "not_interested", "not_eligible"]
    if current == "signed":
        return ["paid", "not_paid"]
    following = STEPS[STEPS.index(current) + 1 :]
    return ([following[0]] if following else []) + ["approved", "rejected", "withdrawn"]


async def _partner_lead(session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID) -> Lead:
    lead = await session.scalar(
        select(Lead).where(
            Lead.id == lead_id,
            Lead.organization_id == current.organization_id,
            Lead.deleted_at.is_(None),
            Lead.partner_id.is_not(None),
        )
    )
    if lead is None:
        raise not_found("Partner client")
    return lead


async def _notify(
    session: AsyncSession, lead: Lead, subject: str, paragraphs: list[str], *, always: bool = False
) -> None:
    """Email the partner about one client (unless they switched emails off for it)."""
    if lead.partner_id is None or not (lead.partner_notify or always):
        return
    user = await session.scalar(
        select(PartnerUser).where(PartnerUser.partner_id == lead.partner_id)
    )
    if user is None:
        return
    await partner_email.send(
        session,
        organization_id=lead.organization_id,
        to=user.email,
        template="partner_client_update",
        subject=subject,
        paragraphs=paragraphs,
        link=("Open the Partner Portal", partner_email.web_link("/partner")),
    )


def _client_name(lead: Lead) -> str:
    return f"{lead.first_name} {lead.last_name or ''}".strip()


# --- Staff ---------------------------------------------------------------------------------


async def panel(session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID) -> dict[str, Any]:
    """The Partner section of a lead: milestone, what may follow, shared entries, requests."""
    lead = await _partner_lead(session, current, lead_id)
    shared = (
        await session.scalars(
            select(Activity)
            .where(Activity.lead_id == lead.id, Activity.is_shared_with_partner.is_(True))
            .order_by(Activity.occurred_at.desc())
            .limit(50)
        )
    ).unique()
    requests = (
        await session.scalars(
            select(PartnerDocumentRequest)
            .where(PartnerDocumentRequest.lead_id == lead.id)
            .order_by(PartnerDocumentRequest.created_at.desc())
        )
    ).all()
    documents = {
        d.id: d
        for d in (
            await session.scalars(
                select(PartnerDocument).where(
                    PartnerDocument.id.in_([r.document_id for r in requests if r.document_id])
                )
            )
        ).all()
    }
    return {
        "milestone": lead.partner_milestone,
        "milestone_at": lead.partner_milestone_at,
        "allowed": allowed_next(lead.partner_milestone),
        "can_correct": current.is_super_admin,
        "notify": lead.partner_notify,
        "shared": [_shared_out(a, staff=True) for a in shared],
        "requests": [_request_out(r, documents.get(r.document_id)) for r in requests],
    }


def _shared_out(activity: Activity, *, staff: bool) -> dict[str, Any]:
    meta = activity.meta or {}
    return {
        "id": activity.id,
        "type": activity.type,
        "at": activity.occurred_at,
        "milestone": meta.get("to"),
        "milestone_label": LABEL.get(str(meta.get("to"))) if meta.get("to") else None,
        "message": activity.notes,
        "by": (activity.user.full_name if activity.user else None) if staff else None,
    }


def _request_out(req: PartnerDocumentRequest, document: PartnerDocument | None) -> dict[str, Any]:
    return {
        "id": req.id,
        "title": req.title,
        "note": req.note,
        "status": req.status,
        "created_at": req.created_at,
        "fulfilled_at": req.fulfilled_at,
        "document_id": document.id if document else None,
        "file_name": document.file_name if document else None,
    }


async def set_milestone(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    lead_id: uuid.UUID,
    milestone: str,
    message: str | None,
) -> None:
    """Move the client to the next milestone (or correct it: Super Admin)."""
    lead = await _partner_lead(session, current, lead_id)
    if milestone not in ALL:
        raise invalid("invalid_milestone", "Unknown milestone.")
    before = lead.partner_milestone
    if milestone == before:
        return
    correction = milestone not in allowed_next(before)
    if correction and not current.is_super_admin:
        raise invalid(
            "milestone_not_allowed",
            f"From {LABEL.get(before or '', 'the start')} the client can move to: "
            + ", ".join(LABEL[m] for m in allowed_next(before))
            + ".",
        )
    now = _now()
    message = (message or "").strip() or None
    lead.partner_milestone, lead.partner_milestone_at = milestone, now
    lead.last_activity_at, lead.last_activity_note = now, f"Partner milestone: {LABEL[milestone]}"
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=current.user.id,
            type="partner_milestone_changed",
            occurred_at=now,
            notes=message,
            meta={"from": before, "to": milestone, "correction": correction},
            is_shared_with_partner=True,
        )
    )
    if correction:
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="lead",
            entity_id=lead.id,
            action="partner_milestone_corrected",
            changes={"partner_milestone": [before, milestone]},
            request=request,
        )
    paragraphs = [f"Your client {_client_name(lead)} is now at: {LABEL[milestone]}."]
    if message:
        paragraphs.append(message)
    await _notify(session, lead, f"Update on {_client_name(lead)}: {LABEL[milestone]}", paragraphs)
    await session.commit()


async def follow_processing_stage(
    session: AsyncSession, lead: Lead, milestone: str, actor_user_id: uuid.UUID
) -> bool:
    """A processing file reached a stage mapped to ``milestone``: move the client forward.

    Never moves a client back or out of an outcome; the caller commits. Returns whether
    the milestone moved (and so the partner was told).
    """
    if lead.partner_id is None or milestone not in STEPS or lead.partner_milestone in OUTCOMES:
        return False
    before = lead.partner_milestone
    if before in STEPS and STEPS.index(milestone) <= STEPS.index(before):
        return False
    now = _now()
    lead.partner_milestone, lead.partner_milestone_at = milestone, now
    lead.last_activity_at, lead.last_activity_note = now, f"Partner milestone: {LABEL[milestone]}"
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=actor_user_id,
            type="partner_milestone_changed",
            occurred_at=now,
            meta={"from": before, "to": milestone, "correction": False, "via": "processing"},
            is_shared_with_partner=True,
        )
    )
    await _notify(
        session,
        lead,
        f"Update on {_client_name(lead)}: {LABEL[milestone]}",
        [f"Your client {_client_name(lead)} is now at: {LABEL[milestone]}."],
    )
    return True


async def share_stage(
    session: AsyncSession, lead: Lead, file_number: str, stage: str, actor_user_id: uuid.UUID
) -> None:
    """P7: the client's file reached a stage with a client-facing label: tell the partner.

    A shared timeline entry, and an email unless they switched emails off for this client.
    The caller commits.
    """
    if lead.partner_id is None:
        return
    now = _now()
    message = f"Application {file_number} is now at: {stage}"
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=actor_user_id,
            type="partner_update_shared",
            occurred_at=now,
            notes=message,
            meta={"via": "processing", "file_number": file_number, "stage": stage},
            is_shared_with_partner=True,
        )
    )
    await _notify(
        session,
        lead,
        f"Update on {_client_name(lead)}: {stage}",
        [f"Your client {_client_name(lead)}'s application {file_number} is now at: {stage}."],
    )


async def share_update(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID, message: str
) -> None:
    """A message the partner sees on the client's timeline (and by email)."""
    lead = await _partner_lead(session, current, lead_id)
    message = message.strip()
    if len(message) < 2:
        raise invalid("message_required", "Write the update.")
    now = _now()
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=current.user.id,
            type="partner_update_shared",
            occurred_at=now,
            notes=message,
            meta={},
            is_shared_with_partner=True,
        )
    )
    lead.last_activity_at, lead.last_activity_note = now, "Update shared with partner"
    await _notify(
        session,
        lead,
        f"Update on {_client_name(lead)}",
        [f"TEG shared an update about your client {_client_name(lead)}:", message],
    )
    await session.commit()


async def request_document(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID, title: str, note: str | None
) -> None:
    """Ask the partner for a document about this client (always emailed)."""
    lead = await _partner_lead(session, current, lead_id)
    title = title.strip()
    if len(title) < 2:
        raise invalid("title_required", "Say which document you need.")
    now = _now()
    session.add(
        PartnerDocumentRequest(
            organization_id=lead.organization_id,
            partner_id=lead.partner_id,
            lead_id=lead.id,
            title=title,
            note=(note or "").strip() or None,
            requested_by_user_id=current.user.id,
        )
    )
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=current.user.id,
            type="partner_document_requested",
            occurred_at=now,
            notes=title,
            meta={"note": (note or "").strip() or None},
            is_shared_with_partner=True,
        )
    )
    lead.last_activity_at, lead.last_activity_note = now, f"Document requested: {title}"
    paragraphs = [f"TEG needs a document for your client {_client_name(lead)}: {title}."]
    if note and note.strip():
        paragraphs.append(note.strip())
    paragraphs.append("Please upload it from the client's page in the Partner Portal.")
    await _notify(
        session, lead, f"Document needed for {_client_name(lead)}", paragraphs, always=True
    )
    await session.commit()


async def cancel_request(
    session: AsyncSession, current: CurrentUser, request_id: uuid.UUID
) -> None:
    """Withdraw an open document request."""
    req = await session.scalar(
        select(PartnerDocumentRequest).where(
            PartnerDocumentRequest.id == request_id,
            PartnerDocumentRequest.organization_id == current.organization_id,
        )
    )
    if req is None:
        raise not_found("Document request")
    if req.status != "open":
        raise AppError(409, "not_open", "Only open requests can be cancelled.")
    req.status, req.cancelled_at = "cancelled", _now()
    await session.commit()


# --- Partner ---------------------------------------------------------------------------------


async def _partner_registration(
    session: AsyncSession, context: PartnerContext, registration_id: uuid.UUID
) -> tuple[PartnerClientRegistration, Lead | None]:
    reg = await session.scalar(
        select(PartnerClientRegistration).where(
            PartnerClientRegistration.id == registration_id,
            PartnerClientRegistration.partner_id == context.partner_id,
        )
    )
    if reg is None:
        raise not_found("Client")
    lead = None
    if reg.lead_id:
        candidate = await session.get(Lead, reg.lead_id)
        if (
            candidate
            and candidate.partner_id == context.partner_id
            and candidate.deleted_at is None
        ):
            lead = candidate
    return reg, lead


async def client_detail(
    session: AsyncSession, context: PartnerContext, registration_id: uuid.UUID
) -> dict[str, Any]:
    """One client for the partner: milestone, shared timeline, document requests."""
    reg, lead = await _partner_registration(session, context, registration_id)
    out: dict[str, Any] = {
        "id": reg.id,
        "client_name": reg.client_name,
        "email": reg.email,
        "phone": reg.phone_e164,
        "registered_at": reg.registered_at,
        "attributed": lead is not None,
        "milestone": None,
        "milestone_label": None,
        "milestone_at": None,
        "notify": False,
        "timeline": [],
        "requests": [],
    }
    if lead is None:
        return out
    shared = (
        await session.scalars(
            select(Activity)
            .where(Activity.lead_id == lead.id, Activity.is_shared_with_partner.is_(True))
            .order_by(Activity.occurred_at.desc())
            .limit(100)
        )
    ).unique()
    requests = (
        await session.scalars(
            select(PartnerDocumentRequest)
            .where(
                PartnerDocumentRequest.lead_id == lead.id,
                PartnerDocumentRequest.status != "cancelled",
            )
            .order_by(PartnerDocumentRequest.created_at.desc())
        )
    ).all()
    documents = {
        d.id: d
        for d in (
            await session.scalars(
                select(PartnerDocument).where(
                    PartnerDocument.id.in_([r.document_id for r in requests if r.document_id])
                )
            )
        ).all()
    }
    out.update(
        milestone=lead.partner_milestone,
        milestone_label=LABEL.get(lead.partner_milestone or ""),
        milestone_at=lead.partner_milestone_at,
        notify=lead.partner_notify,
        timeline=[_shared_out(a, staff=False) for a in shared],
        requests=[_request_out(r, documents.get(r.document_id)) for r in requests],
    )
    from app.services import processing_partner  # noqa: PLC0415 - it imports this module

    out["files"] = await processing_partner.partner_files(session, context.partner_id, lead.id)
    return out


async def set_notify(
    session: AsyncSession, context: PartnerContext, registration_id: uuid.UUID, notify: bool
) -> None:
    """Switch emails about one client on or off."""
    _reg, lead = await _partner_registration(session, context, registration_id)
    if lead is None:
        raise not_found("Client")
    lead.partner_notify = notify
    await session.commit()


async def _open_request(
    session: AsyncSession, context: PartnerContext, request_id: uuid.UUID
) -> tuple[PartnerDocumentRequest, Lead]:
    req = await session.scalar(
        select(PartnerDocumentRequest).where(
            PartnerDocumentRequest.id == request_id,
            PartnerDocumentRequest.partner_id == context.partner_id,
        )
    )
    if req is None:
        raise not_found("Document request")
    if req.status != "open":
        raise AppError(409, "not_open", "This request is already answered or was withdrawn.")
    lead = await session.get(Lead, req.lead_id)
    if lead is None or lead.partner_id != context.partner_id:
        raise not_found("Document request")
    return req, lead


async def start_request_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    request_id: uuid.UUID,
    mime_type: str,
    size_bytes: int,
) -> UploadTicket:
    """Open the upload for a requested document (filed under Clients/<client>/)."""
    req, lead = await _open_request(session, context, request_id)
    safe = "".join(ch if ch.isalnum() else "_" for ch in req.title)[:40].strip("_") or "Document"
    ext = partner_service.MIME_EXT.get(mime_type, "pdf")
    return await partner_service.start_upload(
        session,
        request,
        context.partner,
        kind="client_document",
        mime_type=mime_type,
        size_bytes=size_bytes,
        agreement=None,
        partner_user_id=context.user.id,
        staff_user_id=None,
        lead=lead,
        file_name=f"{context.partner.code}_{lead.first_name}_{safe}.{ext}",
    )


async def complete_request_upload(
    session: AsyncSession,
    context: PartnerContext,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """Record the uploaded document and close the request."""
    req, lead = await _open_request(session, context, request_id)
    document = await partner_service.confirm_upload(
        session, context.partner, document_id, drive_file_id
    )
    if document.lead_id != lead.id or document.kind != "client_document":
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    now = _now()
    req.status, req.document_id, req.fulfilled_at = "fulfilled", document.id, now
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=None,
            type="partner_document_uploaded",
            occurred_at=now,
            notes=req.title,
            meta={"document_id": str(document.id), "file": document.file_name},
            is_shared_with_partner=True,
        )
    )
    lead.last_activity_at, lead.last_activity_note = now, f"Partner uploaded: {req.title}"
    await session.commit()


async def dashboard(session: AsyncSession, context: PartnerContext) -> dict[str, Any]:
    """Counts by milestone, open document requests and the latest updates."""
    partner_id = context.partner_id
    milestone = func.coalesce(Lead.partner_milestone, literal_column("'new'")).label("milestone")
    counts = dict(
        (
            await session.execute(
                select(milestone, func.count())
                .where(Lead.partner_id == partner_id, Lead.deleted_at.is_(None))
                .group_by(literal_column("milestone"))
            )
        ).all()
    )
    open_requests = await session.scalar(
        select(func.count())
        .select_from(PartnerDocumentRequest)
        .join(Lead, Lead.id == PartnerDocumentRequest.lead_id)
        .where(
            PartnerDocumentRequest.partner_id == partner_id,
            PartnerDocumentRequest.status == "open",
            Lead.partner_id == partner_id,
        )
    )
    recent = (
        await session.execute(
            select(Activity, PartnerClientRegistration.id, Lead.first_name, Lead.last_name)
            .join(Lead, Lead.id == Activity.lead_id)
            .join(PartnerClientRegistration, PartnerClientRegistration.lead_id == Lead.id)
            .where(
                Lead.partner_id == partner_id,
                PartnerClientRegistration.partner_id == partner_id,
                Activity.is_shared_with_partner.is_(True),
            )
            .order_by(Activity.occurred_at.desc())
            .limit(15)
        )
    ).all()
    return {
        "counts": {key: int(value) for key, value in counts.items()},
        "clients": int(sum(counts.values())),
        "open_requests": int(open_requests or 0),
        "recent": [
            {
                **_shared_out(activity, staff=False),
                "client_id": registration_id,
                "client_name": f"{first} {last or ''}".strip(),
            }
            for activity, registration_id, first, last in recent
        ],
    }
