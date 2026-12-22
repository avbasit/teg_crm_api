"""Processing P8 part 2a: renewals (valid-until dates, renewal files) and the company link."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.common import ErrorResponse
from app.schemas.processing import FileDetail
from app.schemas.processing_renewals import (
    CompanyLinkIn,
    CompanyOptions,
    RenewalList,
    ValidUntilSave,
)
from app.services import processing_renewals
from app.services.processing_service import MENU as FILES

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 503)}
FILE_VIEW = RequirePermission(FILES, "view")
RENEWALS = RequirePermission("processing.renewals", "view")


@router.get(
    "/processing/renewals", response_model=RenewalList, responses=ERRORS, dependencies=[RENEWALS]
)
async def renewals(
    current: CurrentUserDep,
    session: DbSession,
    days: Annotated[int, Query(ge=1, le=365)] = 90,
    program_id: uuid.UUID | None = None,
    mine: bool = False,
) -> RenewalList:
    """Files whose visas or cards expire within ``days`` (and expired ones), soonest first."""
    return await processing_renewals.renewals(
        session, current, days=days, program_id=program_id, mine=mine
    )


@router.put(
    "/processing/files/{file_id}/valid-until",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def save_valid_until(
    file_id: uuid.UUID,
    body: ValidUntilSave,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Set or clear applicants' valid-until dates (renewal reminders follow them)."""
    return await processing_renewals.save_valid_until(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/renewal",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def open_renewal(
    file_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """Open a renewal file: applicants and documents still valid are copied over."""
    return await processing_renewals.open_renewal(session, request, current, file_id)


@router.get(
    "/processing/files/{file_id}/companies",
    response_model=CompanyOptions,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def company_options(
    file_id: uuid.UUID,
    current: CurrentUserDep,
    session: DbSession,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> CompanyOptions:
    """Companies to link: the client's own, or matches for a search."""
    return await processing_renewals.company_options(session, current, file_id, search)


@router.put(
    "/processing/files/{file_id}/company",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def link_company(
    file_id: uuid.UUID,
    body: CompanyLinkIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Link the file to a company from Business Formation (or unlink it)."""
    return await processing_renewals.link_company(
        session, request, current, file_id, body.business_entity_id
    )
