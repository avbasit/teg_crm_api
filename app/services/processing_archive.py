"""Processing P8 part 1: Archive offline (decided 22 Dec 2026, instead of retention periods).

A completed, refused or withdrawn file's documents go to TEG's own hard drive: the browser
downloads every stored file (all document versions, KYC evidence, proofs of payment) as one
zip, then the API moves them out of Google Drive (to the Shared Drive's bin, recoverable for
30 days) and marks the file *Archived offline*. The file record stays (applicants, stages,
payments), so reports, renewals and commission keep working; downloads and reopening stop.

Who: ``processing.files`` A (Super Admin, Administrator, Head of Processing: the people who
close and reopen files).
"""

import uuid
from pathlib import PurePath

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, forbidden, invalid
from app.integrations.drive import DriveError, get_drive
from app.models.processing import (
    Applicant,
    DocumentVersion,
    FileDocument,
    FilePayment,
    KycEvidence,
    KycRecord,
    ProcessingFile,
)
from app.repositories.audit_repository import add_audit_log
from app.schemas.processing_reports import ArchiveIn, ArchiveItem, ArchivePack
from app.services import partner_service
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_kyc import _safe, _unique
from app.services.processing_service import (
    HEAD_OFFICE_TZ,
    MENU,
    STATUS_LABEL,
    _activity,
    get_file,
    not_archived,
)

ARCHIVABLE = ("completed", "refused", "withdrawn")


def can_archive(current: CurrentUser, file: ProcessingFile) -> bool:
    """Whether the caller may archive this file now."""
    return current.can(MENU, "assign") and file.status in ARCHIVABLE and file.archived_at is None


def _check(current: CurrentUser, file: ProcessingFile) -> None:
    if not current.can(MENU, "assign"):
        raise forbidden("Only a Super Admin, Administrator or Head of Processing archives files.")
    not_archived(file)
    if file.status not in ARCHIVABLE:
        raise invalid(
            "not_archivable",
            f"This file is {STATUS_LABEL[file.status].lower()}. "
            "Only completed, refused or withdrawn files are archived.",
        )


async def _stored(session: AsyncSession, file: ProcessingFile) -> list[tuple[ArchiveItem, str]]:
    """Every stored file of the case, with its Drive id (removed documents included)."""
    prefix = get_settings().api_prefix
    names = {
        a.id: a.full_name
        for a in (await session.scalars(select(Applicant).where(Applicant.file_id == file.id)))
    }
    used: set[str] = {"00 index.txt"}
    out: list[tuple[ArchiveItem, str]] = []
    documents = {
        d.id: d
        for d in (
            await session.scalars(select(FileDocument).where(FileDocument.file_id == file.id))
        ).unique()
    }
    if documents:
        versions = await session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id.in_(documents),
                DocumentVersion.status == "active",
                DocumentVersion.drive_file_id.is_not(None),
            )
            .order_by(DocumentVersion.document_id, DocumentVersion.version)
        )
        for v in versions.unique():
            doc = documents[v.document_id]
            owner = _safe(
                names.get(doc.applicant_id, "Application") if doc.applicant_id else "Application"
            )
            name = _safe(f"{doc.name} v{v.version}") + PurePath(v.file_name).suffix.lower()
            out.append(
                (
                    ArchiveItem(
                        path=_unique(f"Documents/{owner}/{name}", used),
                        url=f"{prefix}/processing/document-versions/{v.id}/file",
                        mime_type=v.mime_type,
                        size_bytes=int(v.size_bytes),
                    ),
                    v.drive_file_id or "",
                )
            )
    records = {
        r.id: r
        for r in (await session.scalars(select(KycRecord).where(KycRecord.file_id == file.id)))
    }
    if records:
        for e in await session.scalars(
            select(KycEvidence).where(
                KycEvidence.record_id.in_(records),
                KycEvidence.status == "active",
                KycEvidence.drive_file_id.is_not(None),
            )
        ):
            owner = _safe(names.get(records[e.record_id].applicant_id, "Applicant"))
            out.append(
                (
                    ArchiveItem(
                        path=_unique(f"KYC evidence/{owner}/{_safe(e.file_name)}", used),
                        url=f"{prefix}/processing/kyc-evidence/{e.id}/file",
                        mime_type=e.mime_type,
                        size_bytes=int(e.size_bytes),
                    ),
                    e.drive_file_id or "",
                )
            )
    for p in await session.scalars(
        select(FilePayment).where(
            FilePayment.file_id == file.id,
            FilePayment.proof_status == "active",
            FilePayment.proof_drive_file_id.is_not(None),
        )
    ):
        suffix = PurePath(p.proof_file_name or "").suffix.lower()
        out.append(
            (
                ArchiveItem(
                    path=_unique(f"Payments/{_safe(p.label)} proof{suffix}", used),
                    url=f"{prefix}/processing/payments/{p.id}/proof",
                    mime_type=p.proof_mime_type or "application/octet-stream",
                    size_bytes=int(p.proof_size_bytes or 0),
                ),
                p.proof_drive_file_id or "",
            )
        )
    return out


def _index(file: ProcessingFile, items: list[ArchiveItem]) -> str:
    closed = (
        file.closed_at.astimezone(HEAD_OFFICE_TZ).strftime("%d %b %Y") if file.closed_at else ""
    )
    lines = [
        f"TEG CRM archive: {file.file_number}",
        f"Client: {file.client_name}",
        f"Programme: {file.program.name}",
        f"Status: {STATUS_LABEL[file.status]}{f' on {closed}' if closed else ''}",
        f"Made: {now_utc().astimezone(HEAD_OFFICE_TZ):%d %b %Y %H:%M} (Dubai)",
        "",
        f"{len(items)} files:",
        *(f"- {item.path}" for item in items),
    ]
    return "\r\n".join(lines) + "\r\n"


async def pack(session: AsyncSession, current: CurrentUser, file_id: uuid.UUID) -> ArchivePack:
    """What goes into the archive zip (the browser fetches each file and builds it)."""
    file = await get_file(session, current, file_id)
    _check(current, file)
    items = [item for item, _ in await _stored(session, file)]
    return ArchivePack(
        zip_name=f"{_safe(file.file_number)} - {_safe(file.client_name)} archive.zip",
        items=items,
        index_text=_index(file, items),
    )


async def archive(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: ArchiveIn,
) -> None:
    """The zip was saved: move the documents out of Google Drive and mark the file."""
    file = await get_file(session, current, file_id)
    _check(current, file)
    stored = await _stored(session, file)
    if len(stored) != body.item_count:
        raise AppError(
            409,
            "archive_changed",
            "The file's documents changed while you were downloading. Download the archive again.",
        )
    drive = get_drive()
    try:
        for _item, drive_id in stored:
            await drive.delete(drive_id)
        for folder in {file.drive_folder_id, file.payments_folder_id} - {None}:
            await drive.delete(folder)  # type: ignore[arg-type]
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    now = now_utc()
    file.archived_at, file.archived_by_user_id = now, current.user.id
    file.archived_documents = len(stored)
    session.add(
        _activity(file, current, "archived_offline", meta={"documents": len(stored)}, at=now)
    )
    add_audit_log(
        session,
        organization_id=file.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="archived_offline",
        changes={"documents": len(stored), "file_number": file.file_number},
        request=request,
    )
    await session.commit()
