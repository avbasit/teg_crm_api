"""Business Formation: companies TEG formed for its clients (phase 1: records).

Rights (menu `business_formation`): view to read, create to add, edit to change, delete to
remove a company entered by mistake. You see the companies of the leads you can see.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.business import (
    BusinessEntityCreate,
    BusinessEntityOut,
    BusinessEntityUpdate,
    CompanyWithClient,
)
from app.schemas.common import ErrorResponse, Page
from app.services import business_service
from app.services.business_service import ListFilters

router = APIRouter(tags=["business formation"], responses={403: {"model": ErrorResponse}})
MENU = "business_formation"
ERRORS = {404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}


@router.get(
    "/leads/{lead_id}/business-entities",
    response_model=list[BusinessEntityOut],
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "view")],
)
async def lead_companies(
    lead_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> list[BusinessEntityOut]:
    """The companies formed for this client."""
    return await business_service.list_for_lead(session, current, lead_id)


@router.post(
    "/leads/{lead_id}/business-entities",
    response_model=BusinessEntityOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
)
async def add_company(
    lead_id: uuid.UUID,
    body: BusinessEntityCreate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> BusinessEntityOut:
    """Add a company (the lead must be on a Business Formation programme)."""
    return await business_service.create(session, request, current, lead_id, body)


@router.post(
    "/business-entities",
    response_model=BusinessEntityOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
)
async def add_company_for_client(
    body: CompanyWithClient, request: Request, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Business Formation page › Add company: pick an existing lead or enter a new client.

    A new client becomes a lead owned by you. The lead's programme becomes Business
    Formation if it isn't one already (shown on its timeline).
    """
    return await business_service.create_with_client(session, request, current, body)


@router.get(
    "/business-entities",
    response_model=Page[BusinessEntityOut],
    dependencies=[RequirePermission(MENU, "view")],
)
async def list_companies(
    current: CurrentUserDep,
    session: DbSession,
    status_: Annotated[Literal["active", "liquidated"] | None, Query(alias="status")] = None,
    due: Literal["due_soon", "overdue"] | None = None,
    obligation: Literal["renewal", "ct_filing", "vat_filing"] | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[BusinessEntityOut]:
    """Every company you can see, soonest due first. Due soon = within 30 days."""
    total, items = await business_service.list_all(
        session, current, ListFilters(status_, due, obligation, search, limit, offset)
    )
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/business-entities/{entity_id}",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "view")],
)
async def get_company(
    entity_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """One company record."""
    return await business_service.one(session, current, entity_id)


@router.patch(
    "/business-entities/{entity_id}",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "edit")],
)
async def update_company(
    entity_id: uuid.UUID,
    body: BusinessEntityUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> BusinessEntityOut:
    """Change a company's details or dates."""
    return await business_service.update(session, request, current, entity_id, body)


@router.delete(
    "/business-entities/{entity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "delete")],
)
async def delete_company(
    entity_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Remove a company entered by mistake."""
    await business_service.delete(session, request, current, entity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
