"""Settings > Security: the two-step sign-in deadline, who has it, resetting a lost phone."""

import uuid

from fastapi import APIRouter, Request

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.auth import SecurityIn, SecuritySettings
from app.schemas.common import ErrorResponse
from app.services import two_factor

router = APIRouter(tags=["settings"], responses={403: {"model": ErrorResponse}})
ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
MENU = two_factor.SECURITY_MENU


@router.get(
    "/settings/security",
    response_model=SecuritySettings,
    dependencies=[RequirePermission(MENU, "view")],
)
async def security(current: CurrentUserDep, session: DbSession) -> SecuritySettings:
    """When two-step sign-in becomes required, and which staff have set it up."""
    return await two_factor.overview(session, current)


@router.put(
    "/settings/security",
    response_model=SecuritySettings,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "edit")],
)
async def save_security(
    body: SecurityIn, request: Request, current: CurrentUserDep, session: DbSession
) -> SecuritySettings:
    """Move the date from which staff must use two-step sign-in."""
    return await two_factor.set_deadline(session, request, current, body.two_factor_required_from)


@router.post(
    "/settings/security/users/{user_id}/reset-two-factor",
    response_model=SecuritySettings,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "edit")],
)
async def reset_two_factor(
    user_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> SecuritySettings:
    """A lost phone: clear the user's two-step sign-in and trusted devices, end their sessions.

    They set it up again at their next sign-in.
    """
    return await two_factor.reset(session, request, current, user_id)
