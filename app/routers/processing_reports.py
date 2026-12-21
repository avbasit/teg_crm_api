"""Processing P8 part 1: Processing › Reports and Archive offline."""

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from app.core.database import DbSession
from app.core.errors import invalid
from app.dependencies import CurrentUserDep, RequirePermission
from app.repositories.audit_repository import log_export
from app.schemas.common import ErrorResponse
from app.schemas.processing_reports import ArchiveIn, ArchivePack, ProcessingReport
from app.services import processing_archive, processing_reports
from app.services.processing_service import HEAD_OFFICE_TZ
from app.services.processing_service import MENU as FILES

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 503)}
VIEW = RequirePermission(processing_reports.MENU, "view")
EXPORT = RequirePermission(processing_reports.MENU, "export")
FILE_VIEW = RequirePermission(FILES, "view")
MAX_DAYS = 3 * 366


def _filters(
    date_from: date | None,
    date_to: date | None,
    program_id: uuid.UUID | None,
    office_id: uuid.UUID | None,
) -> processing_reports.Filters:
    start, end = processing_reports.default_period(datetime.now(HEAD_OFFICE_TZ).date())
    start, end = date_from or start, date_to or end
    if start > end:
        raise invalid("invalid_period", "The start of the period is after its end.")
    if (end - start).days > MAX_DAYS:
        raise invalid("invalid_period", "Choose a period of up to 3 years.")
    return processing_reports.Filters(start, end, program_id, office_id)


@router.get(
    "/processing/reports",
    response_model=ProcessingReport,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def report(
    current: CurrentUserDep,
    session: DbSession,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    program_id: Annotated[uuid.UUID | None, Query()] = None,
    office_id: Annotated[uuid.UUID | None, Query()] = None,
) -> ProcessingReport:
    """Files by month, outcomes, stage times, hand-over, workload, money and partners."""
    filters = _filters(date_from, date_to, program_id, office_id)
    return await processing_reports.build(session, current, filters)


@router.get("/processing/reports/export", responses=ERRORS, dependencies=[EXPORT])
async def export(
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    program_id: Annotated[uuid.UUID | None, Query()] = None,
    office_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Response:
    """The same report as an Excel workbook (logged as a download)."""
    filters = _filters(date_from, date_to, program_id, office_id)
    built = await processing_reports.build(session, current, filters)
    content = processing_reports.excel(built)
    await log_export(
        session,
        request,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        what="report:processing",
        details={
            "from": str(filters.date_from),
            "to": str(filters.date_to),
            "program_id": str(program_id) if program_id else None,
            "office_id": str(office_id) if office_id else None,
        },
    )
    name = f"teg-processing-report-{filters.date_from}-to-{filters.date_to}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/processing/files/{file_id}/archive",
    response_model=ArchivePack,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def archive_pack(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> ArchivePack:
    """What goes into the archive zip; the browser fetches each file and builds it."""
    return await processing_archive.pack(session, current, file_id)


@router.post(
    "/processing/files/{file_id}/archive",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def archive(
    file_id: uuid.UUID,
    body: ArchiveIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """The zip is saved: move the documents out of Google Drive and mark the file archived."""
    await processing_archive.archive(session, request, current, file_id, body)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
