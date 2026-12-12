"""`/staff-commission`: commission for TEG staff (menu ``staff_commission``).

Every role can view, within its data scope (own, team, reporting line or all); only Super
Admin can change rates (edit right). Unrelated to B2B partner commission.
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.routers.partner import ERRORS
from app.schemas.staff_commission import StaffCommissionOut, StaffRateIn
from app.services import staff_commission_service

router = APIRouter(prefix="/staff-commission", tags=["staff commission"])
MENU = staff_commission_service.MENU


@router.get(
    "",
    response_model=StaffCommissionOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "view")],
    summary="Staff commission",
)
async def staff_commission(
    current: CurrentUserDep,
    session: DbSession,
    date_from: Annotated[date | None, Query(description="Default: the 1st of this month.")] = None,
    date_to: Annotated[date | None, Query(description="Default: today.")] = None,
    user_id: Annotated[uuid.UUID | None, Query(description="Only this staff member.")] = None,
) -> StaffCommissionOut:
    """Rates, and the commission earned on deals closed in the period (days inclusive)."""
    return await staff_commission_service.overview(session, current, date_from, date_to, user_id)


@router.put(
    "/rates",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "edit")],
    summary="Set a staff commission rate",
)
async def set_rate(
    body: StaffRateIn, request: Request, current: CurrentUserDep, session: DbSession
) -> None:
    """Set (or clear, with `rate_type: null`) the standard or a staff member's own rate."""
    await staff_commission_service.set_rate(session, request, current, body)
