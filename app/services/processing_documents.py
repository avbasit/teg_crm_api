"""Processing P3: document checklists (Settings) and the documents on a file (File 360).

Checklists: one per programme, edited by the Super Admin (``settings.document_checklists``
edit right). Each item says who provides it, whether it is required, how long it stays
valid, and whether it needs an apostille, a translation or a certified copy.

Documents on a file (menu ``processing.files``): anyone who can work on the file (edit
right) uploads, sets details and statuses, adds and removes documents. Marking a document
verified or needing correction (and undoing that) is for the file's case manager and
support staff, and for Head of Processing and up on every file (decided 20 Dec 2026).

Statuses: Requested -> Received (set by an upload) -> Under review -> Needs correction
(reason) or Verified -> Submitted; Not applicable needs a reason. A new upload sends a
document back to Received. Files live in Google Drive under
``TEG Files / <Programme> / <File no.> - <Client> / <Applicant>``; the folders are made on
the first upload, and staff open files through the CRM, never by a Drive link.
"""

import copy
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import PurePath
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import forbidden, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.models.configuration import Program
from app.models.organization import Organization
from app.models.processing import (
    Applicant,
    DocumentRequirement,
    DocumentVersion,
    FileDocument,
    ProcessingFile,
)
from app.repositories.audit_repository import add_audit_log, log_document_view
from app.schemas.processing_documents import (
    ChecklistOut,
    ChecklistSave,
    ChecklistSummary,
    DocumentApplicant,
    DocumentGroup,
    DocumentsAllowed,
    DocumentUploadStart,
    DocumentVersionOut,
    FileDocumentIn,
    FileDocumentOut,
    FileDocumentsOut,
    FileDocumentUpdate,
    RequirementOut,
)
from app.schemas.users import UserRef
from app.services import partner_email, partner_service, processing_checklist
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_service import (
    CLOSED,
    HEAD_OFFICE_TZ,
    MENU,
    _activity,
    _open_file,
    can_verify_documents,
    get_file,
    not_archived,
)
from app.services.stage_template_service import _program, _ref

MAX_UPLOAD_MB = 25
PART_BYTES = 3 * 1024 * 1024  # under Vercel's ~4.5 MB response cap
ROOT_FOLDER = "TEG Files"
ACCEPTED = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
STATUS_LABEL = {
    "requested": "Requested",
    "received": "Received",
    "under_review": "Under review",
    "needs_correction": "Needs correction",
    "verified": "Verified",
    "submitted": "Submitted",
    "not_applicable": "Not applicable",
}
RELATION_LABEL = {
    "main": "Main applicant",
    "spouse": "Spouse",
    "child": "Child",
    "parent": "Parent",
    "sibling": "Sibling",
}
VERIFIER_STATUSES = ("verified", "needs_correction")
NEEDS_REASON = ("needs_correction", "not_applicable")


def _today() -> date:
    return now_utc().astimezone(HEAD_OFFICE_TZ).date()


# --- Checklists ------------------------------------------------------------------------------


def _requirement_out(item: DocumentRequirement) -> RequirementOut:
    return RequirementOut.model_validate(item)


async def summaries(session: AsyncSession, current: CurrentUser) -> list[ChecklistSummary]:
    """Every programme with the size of its checklist."""
    programs = (
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id)
            .order_by(Program.is_active.desc(), Program.name)
        )
    ).all()
    rows = (
        await session.execute(
            select(
                DocumentRequirement.program_id,
                func.count(),
                func.count().filter(DocumentRequirement.is_required.is_(True)),
            )
            .where(
                DocumentRequirement.organization_id == current.organization_id,
                DocumentRequirement.deleted_at.is_(None),
            )
            .group_by(DocumentRequirement.program_id)
        )
    ).all()
    sizes = {pid: (int(total), int(required)) for pid, total, required in rows}
    return [
        ChecklistSummary(
            program=_ref(p),
            is_active=p.is_active,
            item_count=sizes.get(p.id, (0, 0))[0],
            required_count=sizes.get(p.id, (0, 0))[1],
        )
        for p in programs
    ]


async def _open_files(session: AsyncSession, program_id: uuid.UUID) -> int:
    return int(
        await session.scalar(
            select(func.count()).where(
                ProcessingFile.program_id == program_id,
                ProcessingFile.status.not_in(CLOSED),
            )
        )
        or 0
    )


async def checklist(
    session: AsyncSession, current: CurrentUser, program_id: uuid.UUID
) -> ChecklistOut:
    """A programme's checklist (empty when none is set up yet)."""
    program = await _program(session, current, program_id)
    items = await processing_checklist.requirements(session, program.id)
    return ChecklistOut(
        program=_ref(program),
        items=[_requirement_out(i) for i in items],
        min_passport_validity_months=program.min_passport_validity_months,
        open_files=await _open_files(session, program.id),
    )


_ITEM_FIELDS = (
    "name",
    "notes",
    "applies_to",
    "is_required",
    "validity_count",
    "validity_unit",
    "needs_apostille",
    "needs_translation",
    "needs_certified",
    "is_passport",
)


async def save_checklist(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    program_id: uuid.UUID,
    body: ChecklistSave,
) -> ChecklistOut:
    """Replace a programme's checklist, in order.

    Items keep their id, so documents already copied onto files stay linked; an item left
    out is retired (files that have it keep their copy).
    """
    program = await _program(session, current, program_id)
    existing = {i.id: i for i in await processing_checklist.requirements(session, program.id)}
    for item in body.items:
        if item.is_passport and item.applies_to == "file":
            raise invalid(
                "passport_per_person",
                f"{item.name}: a passport belongs to a person, not to the whole file.",
            )
        if item.id is not None and item.id not in existing:
            raise invalid("unknown_item", "The checklist changed meanwhile. Reload and try again.")
    before = [{k: getattr(i, k) for k in _ITEM_FIELDS} for i in existing.values()]
    now = now_utc()
    kept: set[uuid.UUID] = set()
    for position, item in enumerate(body.items, start=1):
        values = item.model_dump(include=set(_ITEM_FIELDS))
        row = existing.get(item.id) if item.id else None
        if row is None:
            session.add(
                DocumentRequirement(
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
    for row in existing.values():
        if row.id not in kept:
            row.deleted_at = now
    after = [item.model_dump(include=set(_ITEM_FIELDS)) for item in body.items]
    if before != after:
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="program",
            entity_id=program.id,
            action="document_checklist_saved",
            changes={
                "programme": program.name,
                "documents": [[b["name"] for b in before], [a["name"] for a in after]],
            },
            request=request,
        )
    await session.commit()
    return await checklist(session, current, program.id)


# --- Rights ----------------------------------------------------------------------------------


def can_edit(current: CurrentUser, file: ProcessingFile) -> bool:
    """Upload and change documents: the edit right on an open file."""
    return current.can(MENU, "edit") and file.status not in CLOSED


can_verify = can_verify_documents


def _require_edit(current: CurrentUser, file: ProcessingFile) -> None:
    if not current.can(MENU, "edit"):
        raise forbidden("You can view these documents but not change them.")
    _open_file(file)


# --- The documents tab -----------------------------------------------------------------------


def _version_out(version: DocumentVersion) -> DocumentVersionOut:
    return DocumentVersionOut(
        id=version.id,
        version=version.version,
        file_name=version.file_name,
        mime_type=version.mime_type,
        size_bytes=int(version.size_bytes),
        uploaded_by=UserRef.model_validate(version.uploaded_by) if version.uploaded_by else None,
        by_partner=version.uploaded_by_partner_user_id is not None,
        uploaded_at=version.uploaded_at,
    )


def _document_out(
    document: FileDocument,
    file: ProcessingFile,
    versions: list[DocumentVersion],
    today: date,
) -> FileDocumentOut:
    return FileDocumentOut(
        id=document.id,
        applicant_id=document.applicant_id,
        requirement_id=document.requirement_id,
        name=document.name,
        notes=document.notes,
        is_required=document.is_required,
        validity_count=document.validity_count,
        validity_unit=document.validity_unit,  # type: ignore[arg-type]
        needs_apostille=document.needs_apostille,
        needs_translation=document.needs_translation,
        needs_certified=document.needs_certified,
        is_passport=document.is_passport,
        status=document.status,  # type: ignore[arg-type]
        status_reason=document.status_reason,
        is_apostilled=document.is_apostilled,
        is_translated=document.is_translated,
        is_certified=document.is_certified,
        original_seen=document.original_seen,
        issued_on=document.issued_on,
        expires_on=document.expires_on,
        warnings=processing_checklist.warnings(document, file, today),  # type: ignore[arg-type]
        verified_by=UserRef.model_validate(document.verified_by) if document.verified_by else None,
        verified_at=document.verified_at,
        created_from=document.created_from,  # type: ignore[arg-type]
        versions=[_version_out(v) for v in sorted(versions, key=lambda v: -v.version)],
    )


def _needs(document: FileDocument) -> list[str]:
    needs = []
    if document.needs_apostille and not document.is_apostilled:
        needs.append("apostilled")
    if document.needs_translation and not document.is_translated:
        needs.append("translated")
    if document.needs_certified and not document.is_certified:
        needs.append("certified copy")
    return needs


def missing_text(
    file: ProcessingFile, groups: list[tuple[Applicant | None, list[FileDocument]]]
) -> str:
    """The missing documents as a plain message (WhatsApp keeps the * bold)."""
    blocks: list[str] = []
    for applicant, documents in groups:
        if applicant is not None and not applicant.is_included:
            continue
        wanted = [d for d in documents if d.status in processing_checklist.MISSING]
        if not wanted:
            continue
        wanted.sort(key=lambda d: (not d.is_required, d.status != "needs_correction"))
        title = (
            f"*{applicant.full_name}* ({RELATION_LABEL.get(applicant.relationship_, '')})"
            if applicant
            else "*For the whole application*"
        )
        lines = [title]
        for document in wanted:
            line = f"- {document.name}"
            needs = _needs(document)
            if needs:
                line += f" ({', '.join(needs)})"
            if not document.is_required:
                line += " - optional"
            if document.status == "needs_correction":
                line += f" - please send again: {document.status_reason}"
            elif document.notes:
                line += f" - {document.notes}"
            lines.append(line)
        blocks.append("\n".join(lines))
    head = f"{file.file_number} - {file.program.name}"
    if not blocks:
        return f"{head}\nWe have received all the documents we asked for. Thank you."
    return f"{head}\nDocuments we still need:\n\n" + "\n\n".join(blocks)


async def documents(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID
) -> FileDocumentsOut:
    """The file's documents per applicant, with progress and the missing-documents list."""
    file = await get_file(session, current, file_id)
    return await _documents_of(session, current, file)


async def _documents_of(
    session: AsyncSession, current: CurrentUser, file: ProcessingFile
) -> FileDocumentsOut:
    today = _today()
    applicants = (
        await session.scalars(
            select(Applicant)
            .where(Applicant.file_id == file.id)
            .order_by(Applicant.sort_order, Applicant.created_at)
            .execution_options(populate_existing=True)
        )
    ).all()
    docs = (
        await session.scalars(
            select(FileDocument)
            .where(FileDocument.file_id == file.id, FileDocument.deleted_at.is_(None))
            .order_by(FileDocument.sort_order, FileDocument.created_at)
            .execution_options(populate_existing=True)
        )
    ).all()
    versions: dict[uuid.UUID, list[DocumentVersion]] = {}
    if docs:
        for version in (
            await session.scalars(
                select(DocumentVersion).where(
                    DocumentVersion.document_id.in_([d.id for d in docs]),
                    DocumentVersion.status == "active",
                )
            )
        ).all():
            versions.setdefault(version.document_id, []).append(version)
    by_owner: dict[uuid.UUID | None, list[FileDocument]] = {}
    for doc in docs:
        by_owner.setdefault(doc.applicant_id, []).append(doc)
    ordered: list[tuple[Applicant | None, list[FileDocument]]] = []
    if None in by_owner:
        ordered.append((None, by_owner[None]))
    for applicant in applicants:
        if applicant.is_included or applicant.id in by_owner:
            ordered.append((applicant, by_owner.get(applicant.id, [])))
    groups = []
    pairs: list[tuple[FileDocument, bool]] = []
    for applicant, owned in ordered:
        included = applicant is None or applicant.is_included
        group_pairs = [(d, included) for d in owned]
        pairs += group_pairs
        groups.append(
            DocumentGroup(
                applicant=DocumentApplicant(
                    id=applicant.id,
                    full_name=applicant.full_name,
                    relationship=applicant.relationship_,  # type: ignore[arg-type]
                    is_included=applicant.is_included,
                )
                if applicant
                else None,
                progress=processing_checklist.progress_of(group_pairs),
                documents=[_document_out(d, file, versions.get(d.id, []), today) for d in owned],
            )
        )
    items = await processing_checklist.requirements(session, file.program_id)
    return FileDocumentsOut(
        file_id=file.id,
        groups=groups,
        progress=processing_checklist.progress_of(pairs),
        missing_text=missing_text(file, ordered),
        checklist_items=len(items),
        min_passport_validity_months=file.program.min_passport_validity_months,
        target_submission_date=file.target_submission_date,
        max_upload_mb=MAX_UPLOAD_MB,
        allowed=DocumentsAllowed(edit=can_edit(current, file), verify=can_verify(current, file)),
    )


# --- Changing documents ----------------------------------------------------------------------


async def _document(
    session: AsyncSession, current: CurrentUser, document_id: uuid.UUID
) -> tuple[FileDocument, ProcessingFile]:
    document = await session.get(FileDocument, document_id, populate_existing=True)
    if document is None or document.deleted_at is not None:
        raise not_found("Document")
    file = await get_file(session, current, document.file_id)
    return document, file


async def _owner_name(session: AsyncSession, document: FileDocument) -> str | None:
    if document.applicant_id is None:
        return None
    applicant = await session.get(Applicant, document.applicant_id)
    return applicant.full_name if applicant else None


def _audit(
    session: AsyncSession,
    request: Request,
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
        changes=changes,
        request=request,
    )


async def sync_file(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID
) -> FileDocumentsOut:
    """Update from checklist: add the programme's checklist items the file doesn't have."""
    file = await get_file(session, current, file_id)
    _require_edit(current, file)
    synced = await processing_checklist.sync(session, file, current.user.id, _today())
    if synced.added:
        session.add(
            _activity(
                file,
                current,
                "documents_requested",
                meta={"count": synced.added, "documents": synced.names[:30]},
            )
        )
        _audit(session, request, current, file, "documents_requested", {"count": synced.added})
        await session.commit()
    return await _documents_of(session, current, file)


async def add_document(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: FileDocumentIn,
) -> FileDocumentsOut:
    """Ask for a document that isn't on the programme's checklist (this file only)."""
    file = await get_file(session, current, file_id)
    _require_edit(current, file)
    owner = None
    if body.applicant_id is not None:
        owner = await session.get(Applicant, body.applicant_id)
        if owner is None or owner.file_id != file.id:
            raise invalid("unknown_applicant", "That applicant isn't on this file.")
    elif body.is_passport:
        raise invalid("passport_per_person", "A passport belongs to a person: choose who.")
    last = await session.scalar(
        select(func.max(FileDocument.sort_order)).where(
            FileDocument.file_id == file.id,
            FileDocument.applicant_id == body.applicant_id
            if body.applicant_id
            else FileDocument.applicant_id.is_(None),
        )
    )
    document = FileDocument(
        file_id=file.id,
        applicant_id=body.applicant_id,
        created_from="manual",
        created_by_user_id=current.user.id,
        sort_order=min(int(last or 0) + 1, 32000),
        expires_on=owner.passport_expiry if owner and body.is_passport else None,
        **body.model_dump(exclude={"applicant_id"}),
    )
    session.add(document)
    session.add(
        _activity(
            file,
            current,
            "document_added",
            meta={"document": document.name, "applicant": owner.full_name if owner else None},
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "document_added",
        {"document": document.name, "applicant": owner.full_name if owner else None},
    )
    await session.commit()
    return await _documents_of(session, current, file)


async def update_document(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    document_id: uuid.UUID,
    body: FileDocumentUpdate,
) -> FileDocumentsOut:
    """Change a document's status, flags, dates or details (rules in the module docstring)."""
    document, file = await _document(session, current, document_id)
    _require_edit(current, file)
    fields = body.model_dump(exclude_unset=True)
    for key in ("is_apostilled", "is_translated", "is_certified", "original_seen", "is_required"):
        if key in fields and fields[key] is None:
            fields.pop(key)
    if "name" in fields:
        name = " ".join((fields["name"] or "").split())
        if not name:
            raise invalid("name_required", "Give the document a name.")
        fields["name"] = name
    if "notes" in fields:
        fields["notes"] = (fields["notes"] or "").strip() or None
    before_status = document.status
    status = fields.pop("status", None) or before_status
    reason = fields.pop("status_reason", None)
    changes: dict[str, list[Any]] = {}

    if status != before_status:
        verifier = can_verify(current, file)
        if (status in VERIFIER_STATUSES or before_status in ("verified", "submitted")) and (
            not verifier
        ):
            raise forbidden(
                "Only the file's case manager or support staff, or a Head of Processing, "
                "verifies documents."
            )
        if status in NEEDS_REASON and not reason:
            raise invalid("reason_required", f"Say why it is {STATUS_LABEL[status].lower()}.")
        if status == "verified":
            seen = fields.get("original_seen", document.original_seen)
            uploaded = await session.scalar(
                select(func.count()).where(
                    DocumentVersion.document_id == document.id, DocumentVersion.status == "active"
                )
            )
            if not uploaded and not seen:
                raise invalid(
                    "nothing_to_verify",
                    "Upload the document, or tick Original seen, before verifying it.",
                )
        if status == "submitted" and before_status != "verified":
            raise invalid("verify_first", "Verify the document before marking it submitted.")
        changes["status"] = [before_status, status]
        document.status = status
        document.status_reason = reason if status in NEEDS_REASON else None
        if status == "verified":
            document.verified_by_user_id, document.verified_at = current.user.id, now_utc()
        elif status != "submitted":
            document.verified_by_user_id, document.verified_at = None, None
    elif reason and status in NEEDS_REASON and reason != document.status_reason:
        changes["status_reason"] = [document.status_reason, reason]
        document.status_reason = reason

    for key, value in fields.items():
        if getattr(document, key) != value:
            changes[key] = [getattr(document, key), value]
            setattr(document, key, value)
    if document.validity_count and ("issued_on" in fields):
        worked_out = processing_checklist.expiry(
            document.issued_on, document.validity_count, document.validity_unit
        )
        if worked_out != document.expires_on:
            changes["expires_on"] = [document.expires_on, worked_out]
            document.expires_on = worked_out
    if not changes:
        return await _documents_of(session, current, file)

    owner_name = await _owner_name(session, document)
    if document.is_passport and "expires_on" in changes and document.applicant_id:
        applicant = await session.get(Applicant, document.applicant_id)
        if applicant is not None and document.expires_on is not None:
            applicant.passport_expiry = document.expires_on  # one passport expiry per person
    if "status" in changes:
        session.add(
            _activity(
                file,
                current,
                "document_status",
                body=document.status_reason,
                meta={
                    "document": document.name,
                    "applicant": owner_name,
                    "from": before_status,
                    "to": status,
                },
            )
        )
    printable = {
        k: [v.isoformat() if isinstance(v, date) else v for v in pair]
        for k, pair in changes.items()
    }
    _audit(
        session,
        request,
        current,
        file,
        "document_verified"
        if changes.get("status", [None, None])[1] == "verified"
        else "document_updated",
        {"document": document.name, "applicant": owner_name, **printable},
    )
    await session.commit()
    return await _documents_of(session, current, file)


async def remove_document(
    session: AsyncSession, request: Request, current: CurrentUser, document_id: uuid.UUID
) -> FileDocumentsOut:
    """Take a document off this file (uploads stay in Drive; the checklist won't re-add it)."""
    document, file = await _document(session, current, document_id)
    _require_edit(current, file)
    if document.status in ("verified", "submitted") and not can_verify(current, file):
        raise forbidden("Only someone who verifies documents can remove a verified one.")
    document.deleted_at = now_utc()
    owner_name = await _owner_name(session, document)
    session.add(
        _activity(
            file,
            current,
            "document_removed",
            meta={"document": document.name, "applicant": owner_name},
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "document_removed",
        {"document": document.name, "applicant": owner_name},
    )
    await session.commit()
    return await _documents_of(session, current, file)


# --- Drive folders and uploads ---------------------------------------------------------------


def _folder_name(text: str) -> str:
    clean = " ".join(text.replace("/", "-").replace("\\", "-").split())
    return clean[:150] or "Untitled"


async def _programme_folder(session: AsyncSession, file: ProcessingFile) -> str:
    """``TEG Files / <Programme>`` (made once; renamed when the programme is renamed)."""
    org = await session.scalar(
        select(Organization)
        .where(Organization.id == file.organization_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert org is not None
    settings = copy.deepcopy(org.settings or {})
    config = settings.setdefault("processing", {}).setdefault("drive", {})
    drive = get_drive()
    changed = False
    if not config.get("root"):
        config["root"] = await drive.create_folder(ROOT_FOLDER, drive.root_folder_id)
        changed = True
    programs = config.setdefault("programs", {})
    name = _folder_name(file.program.name)
    entry = programs.get(str(file.program_id))
    if not entry:
        entry = {"folder": await drive.create_folder(name, config["root"]), "name": name}
        programs[str(file.program_id)] = entry
        changed = True
    elif entry.get("name") != name:
        await drive.rename(entry["folder"], name)
        entry["name"] = name
        changed = True
    if changed:
        org.settings = settings
        await session.flush()
    return str(entry["folder"])


async def _folder_for(
    session: AsyncSession, file: ProcessingFile, applicant: Applicant | None
) -> str:
    """The Drive folder for a document: the applicant's, or the file's for file documents.

    The file row is locked while folders are made, so two uploads at once can't make two.
    """
    await session.execute(
        select(ProcessingFile.id).where(ProcessingFile.id == file.id).with_for_update()
    )
    await session.refresh(file, ["drive_folder_id"])
    drive = get_drive()
    made = False
    if not file.drive_folder_id:
        parent = await _programme_folder(session, file)
        file.drive_folder_id = await drive.create_folder(
            _folder_name(f"{file.file_number} - {file.client_name}"), parent
        )
        made = True
    folder = file.drive_folder_id
    if applicant is not None:
        await session.refresh(applicant, ["drive_folder_id"])
        if not applicant.drive_folder_id:
            applicant.drive_folder_id = await drive.create_folder(
                _folder_name(applicant.full_name), file.drive_folder_id
            )
            made = True
        folder = applicant.drive_folder_id
    if made:
        await session.commit()  # keep the folder ids even if the upload is abandoned
    return folder


def accepted_type(file_name: str, mime_type: str) -> str | None:
    """The file's type if it is a PDF, JPG, PNG or iPhone photo (HEIC), else None."""
    suffix = PurePath(file_name).suffix.lower()
    if suffix in ACCEPTED:
        return ACCEPTED[suffix]
    mime = (mime_type or "").lower()
    return mime if mime in set(ACCEPTED.values()) else None


async def start_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    document_id: uuid.UUID,
    body: DocumentUploadStart,
) -> tuple[uuid.UUID, str]:
    """Open a Drive upload for a new version of a document; returns (version id, URL)."""
    document, file = await _document(session, current, document_id)
    _require_edit(current, file)
    mime = accepted_type(body.file_name, body.mime_type)
    if mime is None:
        raise invalid("file_type", "Upload a PDF, JPG, PNG or iPhone photo (HEIC).")
    if body.size_bytes > MAX_UPLOAD_MB * 1024 * 1024:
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
    suffix = PurePath(body.file_name).suffix.lower() or ".pdf"
    try:
        folder = await _folder_for(session, file, applicant)
        origin = request.headers.get("origin") or partner_email.web_link("")
        drive_name = _folder_name(f"{document.name} v{number}") + suffix
        url = await get_drive().start_upload(drive_name, mime, body.size_bytes, folder, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    version = DocumentVersion(
        document_id=document.id,
        version=number,
        status="pending",
        drive_folder_id=folder,
        file_name=(body.file_name.strip() or f"{document.name}{suffix}")[:255],
        mime_type=mime,
        size_bytes=body.size_bytes,
        uploaded_by_user_id=current.user.id,
    )
    session.add(version)
    await session.commit()
    return version.id, url


async def complete_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    version_id: uuid.UUID,
    drive_file_id: str,
) -> FileDocumentsOut:
    """Check what Drive received (right folder, right size), then keep it as a version."""
    version = await session.get(DocumentVersion, version_id, populate_existing=True)
    if version is None or version.status != "pending":
        raise not_found("Upload")
    document, file = await _document(session, current, version.document_id)
    _require_edit(current, file)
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
    if before != "received":
        document.status, document.status_reason = "received", None
        document.verified_by_user_id, document.verified_at = None, None
    owner_name = await _owner_name(session, document)
    session.add(
        _activity(
            file,
            current,
            "document_uploaded",
            meta={
                "document": document.name,
                "applicant": owner_name,
                "version": version.version,
                "from": before,
            },
            at=now,
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "document_uploaded",
        {
            "document": document.name,
            "applicant": owner_name,
            "version": version.version,
            "file_name": version.file_name,
        },
    )
    await session.commit()
    return await _documents_of(session, current, file)


@dataclass
class Part:
    """One part of a document download."""

    file_name: str
    mime_type: str
    content: bytes
    parts: int


async def download(
    session: AsyncSession,
    current: CurrentUser,
    version_id: uuid.UUID,
    part: int,
    request: Request | None = None,
) -> Part:
    """A part of an uploaded document (header ``X-Parts`` says how many there are)."""
    version = await session.get(DocumentVersion, version_id)
    if version is None or version.status != "active" or not version.drive_file_id:
        raise not_found("Document")
    document = await session.get(FileDocument, version.document_id)
    if document is None:
        raise not_found("Document")
    file = await get_file(session, current, document.file_id)  # scope check
    not_archived(file)
    size = int(version.size_bytes)
    parts = max(1, -(-size // PART_BYTES))
    if part < 0 or part >= parts:
        raise invalid("invalid_part", "That part of the file doesn't exist.")
    start = part * PART_BYTES
    end = min(size, start + PART_BYTES) - 1
    try:
        content = (
            await get_drive().download_range(version.drive_file_id, start, end)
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
                "kind": "document",
                "document": document.name,
                "applicant": await _owner_name(session, document),
                "version": version.version,
                "file_name": version.file_name,
            },
        )
    return Part(version.file_name, version.mime_type, content, parts)
