"""Processing P7: the partner's view of their clients' files, and status updates.

Partner Portal (PR-I2, PR-DOC7): a partner sees the files of the clients registered to
them: the stage by its client-facing label, a plain status, the checklist documents still
needed, and notes TEG marked "Partner can see" (or "Client-facing"). They upload
checklist documents; an upload arrives as *Received* and only TEG verifies it. They never
see internal notes, fees, margins, commission or staff names (R2), and every query is
limited to their own partner id, whatever id they send.

Staff (PR-C4): *Send status update* builds a message from the client-facing stage and the
missing documents, to copy into WhatsApp, open in an email to the client, or email to the
partner. Each one sent is on the file timeline.
"""

import re
import uuid
from datetime import datetime
from pathlib import PurePath

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import forbidden, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.models.leads import Contact, Lead
from app.models.partners import Partner, PartnerUser
from app.models.processing import (
    Applicant,
    DocumentVersion,
    FileActivity,
    FileDocument,
    FileStaff,
    ProcessingFile,
)
from app.repositories.audit_repository import add_audit_log
from app.schemas.processing_partner import (
    PartnerFile,
    PartnerFileDocument,
    PartnerFileNote,
    StatusUpdateDraft,
    StatusUpdateIn,
)
from app.services import partner_email, partner_service
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.partner_auth_service import PartnerContext
from app.services.partner_service import UploadTicket
from app.services.processing_documents import (
    MAX_UPLOAD_MB,
    _folder_for,
    _folder_name,
    _needs,
    accepted_type,
    can_edit,
    documents,
)
from app.services.processing_service import CLOSED, MENTION, _activity, _open_file, get_file

# What the partner sees of a file's status: holds are never explained (a compliance hold
# can be sensitive), drafts are not shown.
PARTNER_STATUS = {
    "active": "in_progress",
    "on_hold_client": "on_hold",
    "on_hold_compliance": "on_hold",
    "submitted": "submitted",
    "decision_received": "decision_received",
    "completed": "completed",
    "withdrawn": "withdrawn",
    "refused": "refused",
    "cancelled": "closed",
}
DOCUMENT_STATUS = {
    "requested": "needed",
    "needs_correction": "send_again",
    "received": "with_teg",
    "under_review": "with_teg",
    "verified": "accepted",
    "submitted": "submitted",
}
UPLOADABLE = ("requested", "needs_correction", "received", "under_review")
SHARED_VISIBILITY = ("partner", "client")


def _without_mentions(text: str) -> str:
    """A note as the partner reads it: ``@username`` mentions (staff names) taken out."""
    return re.sub(r"[ \t]{2,}", " ", MENTION.sub("", text)).strip()


def stage_label(file: ProcessingFile) -> str | None:
    """The stage as the client should read it."""
    stage = file.current_stage
    if stage is None:
        return None
    return (stage.client_label or "").strip() or stage.name


# --- Partner Portal ----------------------------------------------------------------------------


async def partner_files(
    session: AsyncSession, partner_id: uuid.UUID, lead_id: uuid.UUID
) -> list[PartnerFile]:
    """The partner's client's files (only files of this partner, never drafts)."""
    files = (
        (
            await session.scalars(
                select(ProcessingFile)
                .where(
                    ProcessingFile.lead_id == lead_id,
                    ProcessingFile.partner_id == partner_id,
                    ProcessingFile.status != "draft",
                )
                .order_by(ProcessingFile.opened_at.desc())
            )
        )
        .unique()
        .all()
    )
    return [await _partner_file(session, file) for file in files]


async def _partner_file(session: AsyncSession, file: ProcessingFile) -> PartnerFile:
    applicants = {
        a.id: a
        for a in (
            await session.scalars(select(Applicant).where(Applicant.file_id == file.id))
        ).all()
    }
    docs = (
        (
            await session.scalars(
                select(FileDocument)
                .where(
                    FileDocument.file_id == file.id,
                    FileDocument.deleted_at.is_(None),
                    FileDocument.status != "not_applicable",
                )
                .order_by(FileDocument.sort_order, FileDocument.created_at)
            )
        )
        .unique()
        .all()
    )
    latest = (
        dict(
            (
                await session.execute(
                    select(DocumentVersion.document_id, func.max(DocumentVersion.uploaded_at))
                    .where(
                        DocumentVersion.document_id.in_([d.id for d in docs]),
                        DocumentVersion.status == "active",
                    )
                    .group_by(DocumentVersion.document_id)
                )
            ).all()
        )
        if docs
        else {}
    )
    is_open = file.status not in CLOSED
    documents: list[PartnerFileDocument] = []
    for doc in docs:
        applicant = applicants.get(doc.applicant_id) if doc.applicant_id else None
        if applicant is not None and not applicant.is_included:
            continue
        documents.append(
            PartnerFileDocument(
                id=doc.id,
                name=doc.name,
                applicant=applicant.full_name if applicant else None,
                status=DOCUMENT_STATUS.get(doc.status, "with_teg"),  # type: ignore[arg-type]
                reason=doc.status_reason if doc.status == "needs_correction" else None,
                is_required=doc.is_required,
                needs=_needs(doc),
                can_upload=is_open and doc.status in UPLOADABLE,
                uploaded_at=latest.get(doc.id),
            )
        )
    notes = (
        (
            await session.scalars(
                select(FileActivity)
                .where(
                    FileActivity.file_id == file.id,
                    FileActivity.visibility.in_(SHARED_VISIBILITY),
                    FileActivity.body.is_not(None),
                )
                .order_by(FileActivity.occurred_at.desc())
                .limit(50)
            )
        )
        .unique()
        .all()
    )
    stages = file.template.stages
    here = next((i for i, s in enumerate(stages) if s.id == file.current_stage_id), None)
    return PartnerFile(
        id=file.id,
        file_number=file.file_number,
        programme=file.program.name,
        stage=stage_label(file),
        stage_since=file.stage_entered_at,
        stage_number=here + 1 if here is not None else None,
        stage_count=len(stages),
        status=PARTNER_STATUS.get(file.status, "in_progress"),  # type: ignore[arg-type]
        opened_at=file.opened_at,
        target_submission_date=file.target_submission_date,
        documents=documents,
        missing=sum(1 for d in documents if d.status in ("needed", "send_again") and d.is_required),
        notes=[
            PartnerFileNote(id=n.id, body=_without_mentions(n.body or ""), at=n.occurred_at)
            for n in notes
        ],
    )


async def _partner_document(
    session: AsyncSession, context: PartnerContext, document_id: uuid.UUID
) -> tuple[FileDocument, ProcessingFile]:
    """A document on one of this partner's open files (anything else is "not found")."""
    document = await session.get(FileDocument, document_id, populate_existing=True)
    file = await session.get(ProcessingFile, document.file_id) if document is not None else None
    if (
        document is None
        or document.deleted_at is not None
        or file is None
        or file.partner_id != context.partner_id
        or file.organization_id != context.partner.organization_id
        or file.status == "draft"
    ):
        raise not_found("Document")
    if document.applicant_id is not None:
        applicant = await session.get(Applicant, document.applicant_id)
        if applicant is None or not applicant.is_included:
            raise not_found("Document")
    _open_file(file)
    if document.status not in UPLOADABLE:
        raise invalid(
            "document_closed", "TEG has already accepted this document. Ask TEG to reopen it."
        )
    return document, file


async def start_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    document_id: uuid.UUID,
    file_name: str,
    mime_type: str,
    size_bytes: int,
) -> UploadTicket:
    """Open a Drive upload for a new version (filed in the file's applicant folder)."""
    document, file = await _partner_document(session, context, document_id)
    mime = accepted_type(file_name, mime_type)
    if mime is None:
        raise invalid("file_type", "Upload a PDF, JPG or PNG.")
    if size_bytes > MAX_UPLOAD_MB * 1024 * 1024:
        raise invalid("file_size", f"Files can be up to {MAX_UPLOAD_MB} MB.")
    applicant = (
        await session.get(Applicant, document.applicant_id) if document.applicant_id else None
    )
    number = (
        int(
            await session.scalar(
                select(func.coalesce(func.max(DocumentVersion.version), 0)).where(
                    DocumentVersion.document_id == document.id
                )
            )
            or 0
        )
        + 1
    )
    suffix = PurePath(file_name).suffix.lower() or ".pdf"
    try:
        folder = await _folder_for(session, file, applicant)
        origin = request.headers.get("origin") or partner_email.web_link("")
        drive_name = _folder_name(f"{document.name} v{number} (partner)") + suffix
        url = await get_drive().start_upload(drive_name, mime, size_bytes, folder, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    version = DocumentVersion(
        document_id=document.id,
        version=number,
        status="pending",
        drive_folder_id=folder,
        file_name=(file_name.strip() or f"{document.name}{suffix}")[:255],
        mime_type=mime,
        size_bytes=size_bytes,
        uploaded_by_partner_user_id=context.user.id,
    )
    session.add(version)
    await session.commit()
    return UploadTicket(document_id=version.id, upload_url=url)


async def complete_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    version_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """Check what Drive received, keep it as a version, set the document to Received."""
    version = await session.get(DocumentVersion, version_id, populate_existing=True)
    if (
        version is None
        or version.status != "pending"
        or version.uploaded_by_partner_user_id is None
    ):
        raise not_found("Upload")
    document, file = await _partner_document(session, context, version.document_id)
    try:
        stored = await get_drive().get_file(drive_file_id)
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if version.drive_folder_id not in stored.parents or stored.size != version.size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    now = now_utc()
    version.status, version.drive_file_id, version.md5 = "active", drive_file_id, stored.md5
    version.uploaded_at = now
    before = document.status
    document.status, document.status_reason = "received", None
    document.verified_by_user_id, document.verified_at = None, None
    applicant = (
        await session.get(Applicant, document.applicant_id) if document.applicant_id else None
    )
    partner_name = context.partner.legal_name or context.partner.code
    staff = [file.case_manager_user_id] + [
        s.user_id
        for s in (await session.scalars(select(FileStaff).where(FileStaff.file_id == file.id)))
    ]
    session.add(
        FileActivity(
            file_id=file.id,
            user_id=None,
            type="partner_document_uploaded",
            meta={
                "document": document.name,
                "applicant": applicant.full_name if applicant else None,
                "version": version.version,
                "from": before,
                "partner": partner_name,
            },
            visibility="partner",
            notified_user_ids=list(dict.fromkeys(i for i in staff if i)),
            occurred_at=now,
        )
    )
    add_audit_log(
        session,
        organization_id=file.organization_id,
        actor_user_id=None,
        entity_type="processing_file",
        entity_id=file.id,
        action="partner_document_uploaded",
        changes={
            "document": document.name,
            "version": version.version,
            "file_name": version.file_name,
            "partner": partner_name,
        },
        request=request,
    )
    await session.commit()


# --- Send status update (staff) ----------------------------------------------------------------


async def _partner_contact(
    session: AsyncSession, file: ProcessingFile
) -> tuple[str | None, str | None]:
    """The partner's name and portal email, when the file came through a partner."""
    if file.partner_id is None:
        return None, None
    partner = await session.get(Partner, file.partner_id)
    user = await session.scalar(
        select(PartnerUser).where(
            PartnerUser.partner_id == file.partner_id, PartnerUser.status == "active"
        )
    )
    name = (partner.legal_name or partner.code) if partner else None
    return name, user.email if user else None


async def _client_contact(
    session: AsyncSession, file: ProcessingFile
) -> tuple[str | None, str | None]:
    email = phone = None
    if file.contact_id:
        contact = await session.get(Contact, file.contact_id)
        if contact is not None:
            email, phone = contact.email, contact.phone_e164
    if (email is None or phone is None) and file.lead_id:
        lead = await session.get(Lead, file.lead_id)
        if lead is not None:
            email = email or lead.email
            phone = phone or lead.phone_e164
    return email, phone


def first_name(full_name: str) -> str:
    """The first word of a name, for "Hello ..."."""
    return (full_name.strip().split() or ["there"])[0]


async def draft(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID
) -> StatusUpdateDraft:
    """The status message: the client-facing stage and the documents still needed."""
    file = await get_file(session, current, file_id)
    missing = (await documents(session, current, file_id)).missing_text.split("\n", 1)[1]
    lines = [
        f"Hello {first_name(file.client_name)},",
        "",
        f"Here is an update on your {file.program.name} application ({file.file_number}).",
    ]
    stage = stage_label(file)
    if file.status in ("on_hold_client",):
        lines.append("Your application is on hold until we hear from you.")
    elif file.status == "submitted":
        lines.append("Your application has been submitted. We are waiting for the decision.")
    elif stage:
        lines.append(f"Where it is now: *{stage}*")
    # No staff name: partners see every update sent (R2). Staff can sign it themselves.
    lines += ["", missing, "", "Kind regards,", "TEG Consultancy"]
    client_email, client_phone = await _client_contact(session, file)
    partner_name, partner_email_address = await _partner_contact(session, file)
    return StatusUpdateDraft(
        text="\n".join(lines),
        client_name=file.client_name,
        client_email=client_email,
        client_phone=client_phone,
        partner_name=partner_name,
        partner_email=partner_email_address,
    )


async def send(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: StatusUpdateIn,
) -> datetime:
    """Log a status update sent to the client, or email it to the partner."""
    file = await get_file(session, current, file_id)
    if not can_edit(current, file):
        raise forbidden("You can't send updates on this file.")
    if body.channel == "email_partner":
        partner_name, to = await _partner_contact(session, file)
        if to is None:
            raise invalid("no_partner", "This file has no partner with a portal login.")
        await partner_email.send(
            session,
            organization_id=file.organization_id,
            to=to,
            template="partner_status_update",
            subject=f"Update on {file.client_name}: {file.file_number}",
            paragraphs=[p for p in body.text.replace("*", "").split("\n\n") if p.strip()],
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )
    entry = _activity(
        file,
        current,
        "status_update_sent",
        body=body.text,
        meta={"channel": body.channel},
        visibility="partner" if body.channel == "email_partner" else "client",
    )
    session.add(entry)
    add_audit_log(
        session,
        organization_id=file.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="status_update_sent",
        changes={"channel": body.channel},
        request=request,
    )
    await session.commit()
    return entry.occurred_at
