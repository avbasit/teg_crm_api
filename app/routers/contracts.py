"""`/contracts`: client contracts. Phase C0 has Settings > Contracts only.

Rights: `settings.contracts` view to read and edit to change the TEG company and
signatory. `contracts.all` and `contracts.approve` are used from phase C1.
"""

from fastapi import APIRouter, Request

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.common import ErrorResponse
from app.schemas.contracts import ContractSettingsIn, ContractSettingsOut
from app.services import contract_settings_service

router = APIRouter(
    prefix="/contracts", tags=["contracts"], responses={403: {"model": ErrorResponse}}
)
SETTINGS_VIEW = RequirePermission("settings.contracts", "view")
SETTINGS_EDIT = RequirePermission("settings.contracts", "edit")


@router.get("/settings", response_model=ContractSettingsOut, dependencies=[SETTINGS_VIEW])
async def get_contract_settings(current: CurrentUserDep, session: DbSession) -> ContractSettingsOut:
    """The TEG company and signatory printed on client contracts."""
    return await contract_settings_service.get_settings_out(session, current)


@router.put(
    "/settings",
    response_model=ContractSettingsOut,
    responses={422: {"model": ErrorResponse}},
    dependencies=[SETTINGS_EDIT],
)
async def put_contract_settings(
    body: ContractSettingsIn, request: Request, current: CurrentUserDep, session: DbSession
) -> ContractSettingsOut:
    """Change the TEG company and signatory (the signatory must be an active Super Admin)."""
    return await contract_settings_service.update_settings(session, request, current, body)
