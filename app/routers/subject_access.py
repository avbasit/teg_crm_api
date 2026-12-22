"""Subject access export (PR-DP4): Super Admin or Compliance Officer."""

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Request, Response

from app.core.database import DbSession
from app.dependencies import CurrentUserDep
from app.schemas.common import ErrorResponse
from app.schemas.subject_access import SubjectAccessPack
from app.services import subject_access

router = APIRouter(tags=["leads"], responses={403: {"model": ErrorResponse}})
ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404)}


@router.get("/leads/{lead_id}/data-export", response_model=SubjectAccessPack, responses=ERRORS)
async def data_export(
    lead_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> SubjectAccessPack:
    """Everything held on the person behind this lead: the list to zip (logged)."""
    return await subject_access.pack(session, request, current, lead_id)


@router.get("/leads/{lead_id}/data-export/workbook", responses=ERRORS)
async def data_export_workbook(
    lead_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> Response:
    """The person's records as an Excel workbook."""
    name, content = await subject_access.workbook(session, current, lead_id)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store",
        },
    )
