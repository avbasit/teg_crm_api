"""Processing P6: KYC/AML records, the Compliance page, compliance pack."""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response

from app.core.config import get_settings
from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.routers.partner import file_response
from app.schemas.common import ErrorResponse
from app.schemas.processing_documents import DocumentUploadStart
from app.schemas.processing_kyc import (
    CompliancePack,
    FileKyc,
    KycIn,
    KycQueue,
    KycUploadComplete,
    KycUploadTicket,
    ReasonIn,
)
from app.services import processing_kyc
from app.services.processing_kyc import MENU

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})

ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}
VIEW = RequirePermission(MENU, "view")
EDIT = RequirePermission(MENU, "edit")
EXPORT = RequirePermission(MENU, "export")


# --- KYC records ---------------------------------------------------------------------------


@router.get(
    "/processing/files/{file_id}/kyc",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def file_kyc(file_id: uuid.UUID, current: CurrentUserDep, session: DbSession) -> FileKyc:
    """The KYC tab: each applicant's record, and what blocks Submitted."""
    return await processing_kyc.file_kyc(session, current, file_id)


@router.put(
    "/processing/files/{file_id}/kyc/{applicant_id}",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def save_kyc(
    file_id: uuid.UUID,
    applicant_id: uuid.UUID,
    body: KycIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileKyc:
    """Start or change an applicant's record (a sent or approved record goes back to open)."""
    return await processing_kyc.save(session, request, current, file_id, applicant_id, body)


@router.post(
    "/processing/kyc/{record_id}/submit",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def submit_kyc(
    record_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileKyc:
    """Send a complete record to the Compliance Officer."""
    return await processing_kyc.submit(session, request, current, record_id)


@router.post(
    "/processing/kyc/{record_id}/approve",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def approve_kyc(
    record_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileKyc:
    """Approve: the Compliance Officer, then a Super Admin for a high-risk applicant."""
    return await processing_kyc.approve(session, request, current, record_id)


@router.post(
    "/processing/kyc/{record_id}/return",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def return_kyc(
    record_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileKyc:
    """Send a record back to the checker with a reason."""
    return await processing_kyc.return_record(session, request, current, record_id, body.reason)


@router.post(
    "/processing/kyc/{record_id}/evidence/uploads",
    response_model=KycUploadTicket,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def start_evidence_upload(
    record_id: uuid.UUID,
    body: DocumentUploadStart,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> KycUploadTicket:
    """Open a Drive upload for a screenshot or report; the browser then sends it to Google."""
    evidence_id, url = await processing_kyc.start_upload(session, request, current, record_id, body)
    if url.startswith("fake-drive://"):  # local runs: the in-memory Drive's dev route
        url = f"{get_settings().api_prefix}/partner/dev-drive/{url.removeprefix('fake-drive://')}"
    return KycUploadTicket(evidence_id=evidence_id, upload_url=url)


@router.post(
    "/processing/kyc-evidence/uploads/complete",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def complete_evidence_upload(
    body: KycUploadComplete, request: Request, current: CurrentUserDep, session: DbSession
) -> FileKyc:
    """Check what Google received and keep it on the record."""
    return await processing_kyc.complete_upload(
        session, request, current, body.evidence_id, body.drive_file_id
    )


@router.delete(
    "/processing/kyc-evidence/{evidence_id}",
    response_model=FileKyc,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def remove_evidence(
    evidence_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileKyc:
    """Take a piece of evidence off the record (it stays in Google Drive)."""
    return await processing_kyc.remove_evidence(session, request, current, evidence_id)


@router.get(
    "/processing/kyc-evidence/{evidence_id}/file",
    responses=ERRORS,
    dependencies=[VIEW],
)
async def evidence_file(
    evidence_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of an evidence file; header ``X-Parts`` says how many."""
    got = await processing_kyc.download(session, current, evidence_id, part, request)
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


@router.get("/processing/kyc", response_model=KycQueue, responses=ERRORS, dependencies=[VIEW])
async def kyc_queue(current: CurrentUserDep, session: DbSession) -> KycQueue:
    """The Compliance page: applicants whose KYC isn't approved yet, and files on hold."""
    return await processing_kyc.queue(session, current)


# --- Compliance pack -----------------------------------------------------------------------


@router.get(
    "/processing/files/{file_id}/compliance-pack",
    response_model=CompliancePack,
    responses=ERRORS,
    dependencies=[EXPORT],
)
async def compliance_pack(
    file_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> CompliancePack:
    """What goes in the file's compliance pack (logged); the browser builds the zip."""
    return await processing_kyc.pack(session, request, current, file_id)


@router.get(
    "/processing/files/{file_id}/compliance-pack/index.pdf",
    responses=ERRORS,
    dependencies=[EXPORT],
)
async def compliance_pack_index(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> Response:
    """The pack's index: the file, each applicant's KYC record and the documents."""
    pdf = await processing_kyc.pack_index(session, current, file_id)
    return file_response("00 Index.pdf", "application/pdf", pdf)
