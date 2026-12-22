"""Processing P3: document checklists (Settings) and the documents on a file (File 360)."""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response, status

from app.core.config import get_settings
from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.common import ErrorResponse
from app.schemas.processing_documents import (
    ChecklistOut,
    ChecklistSave,
    ChecklistSummary,
    DocumentUploadComplete,
    DocumentUploadStart,
    DocumentUploadTicket,
    FileDocumentIn,
    FileDocumentsOut,
    FileDocumentUpdate,
)
from app.schemas.processing_partner import StatusUpdateDraft, StatusUpdateIn
from app.services import processing_documents, processing_partner
from app.services.processing_service import MENU

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
CHECKLISTS = "settings.document_checklists"
ERRORS = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}
VIEW = RequirePermission(MENU, "view")
EDIT = RequirePermission(MENU, "edit")


# --- Checklists ----------------------------------------------------------------------------


@router.get(
    "/settings/document-checklists",
    response_model=list[ChecklistSummary],
    dependencies=[RequirePermission(CHECKLISTS, "view")],
)
async def checklists(current: CurrentUserDep, session: DbSession) -> list[ChecklistSummary]:
    """Every programme with the size of its document checklist."""
    return await processing_documents.summaries(session, current)


@router.get(
    "/settings/document-checklists/{program_id}",
    response_model=ChecklistOut,
    responses=ERRORS,
    dependencies=[RequirePermission(CHECKLISTS, "view")],
)
async def checklist(
    program_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> ChecklistOut:
    """A programme's document checklist."""
    return await processing_documents.checklist(session, current, program_id)


@router.put(
    "/settings/document-checklists/{program_id}",
    response_model=ChecklistOut,
    responses=ERRORS,
    dependencies=[RequirePermission(CHECKLISTS, "edit")],
)
async def save_checklist(
    program_id: uuid.UUID,
    body: ChecklistSave,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> ChecklistOut:
    """Replace a programme's checklist, in order.

    Files already opened keep the documents they were given; Update from checklist on a
    file adds items that are new since.
    """
    return await processing_documents.save_checklist(session, request, current, program_id, body)


# --- Documents on a file -------------------------------------------------------------------


@router.get(
    "/processing/files/{file_id}/documents",
    response_model=FileDocumentsOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def file_documents(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> FileDocumentsOut:
    """The file's documents per applicant, with progress and the missing-documents list."""
    return await processing_documents.documents(session, current, file_id)


@router.post(
    "/processing/files/{file_id}/documents/sync",
    response_model=FileDocumentsOut,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def sync_documents(
    file_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDocumentsOut:
    """Update from checklist: add the programme's checklist items the file doesn't have."""
    return await processing_documents.sync_file(session, request, current, file_id)


@router.post(
    "/processing/files/{file_id}/documents",
    response_model=FileDocumentsOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def add_document(
    file_id: uuid.UUID,
    body: FileDocumentIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDocumentsOut:
    """Ask for a document that isn't on the programme's checklist (this file only)."""
    return await processing_documents.add_document(session, request, current, file_id, body)


@router.patch(
    "/processing/documents/{document_id}",
    response_model=FileDocumentsOut,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def update_document(
    document_id: uuid.UUID,
    body: FileDocumentUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDocumentsOut:
    """Change a document's status, flags, dates or details."""
    return await processing_documents.update_document(session, request, current, document_id, body)


@router.delete(
    "/processing/documents/{document_id}",
    response_model=FileDocumentsOut,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def remove_document(
    document_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDocumentsOut:
    """Take a document off this file (its uploads stay in Google Drive)."""
    return await processing_documents.remove_document(session, request, current, document_id)


@router.post(
    "/processing/documents/{document_id}/uploads",
    response_model=DocumentUploadTicket,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def start_upload(
    document_id: uuid.UUID,
    body: DocumentUploadStart,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> DocumentUploadTicket:
    """Open a Drive upload for a new version; the browser then sends the file to Google."""
    version_id, url = await processing_documents.start_upload(
        session, request, current, document_id, body
    )
    if url.startswith("fake-drive://"):  # local runs: the in-memory Drive's dev route
        url = f"{get_settings().api_prefix}/partner/dev-drive/{url.removeprefix('fake-drive://')}"
    return DocumentUploadTicket(version_id=version_id, upload_url=url)


@router.post(
    "/processing/documents/uploads/complete",
    response_model=FileDocumentsOut,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def complete_upload(
    body: DocumentUploadComplete, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDocumentsOut:
    """Check what Google received and keep it as the document's newest version."""
    return await processing_documents.complete_upload(
        session, request, current, body.version_id, body.drive_file_id
    )


@router.get(
    "/processing/document-versions/{version_id}/file",
    responses=ERRORS,
    dependencies=[VIEW],
)
async def document_file(
    version_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of an uploaded document; header ``X-Parts`` says how many.

    The browser joins the parts. Files are served through the CRM, never by a Drive link.
    """
    got = await processing_documents.download(session, current, version_id, part, request)
    return Response(
        content=got.content,
        media_type="application/octet-stream",
        headers={
            "X-Parts": str(got.parts),
            "X-File-Name": quote(got.file_name),
            "X-File-Type": got.mime_type,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# --- Send status update (P7) ---------------------------------------------------------------------


@router.get(
    "/processing/files/{file_id}/status-update",
    response_model=StatusUpdateDraft,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def status_update_draft(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> StatusUpdateDraft:
    """The message: the client-facing stage and the documents still needed."""
    return await processing_partner.draft(session, current, file_id)


@router.post(
    "/processing/files/{file_id}/status-update",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def status_update_send(
    file_id: uuid.UUID,
    body: StatusUpdateIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Log an update sent to the client (WhatsApp or email), or email it to the partner."""
    await processing_partner.send(session, request, current, file_id, body)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
