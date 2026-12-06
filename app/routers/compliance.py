"""Business Formation reminders: pop-ups, Mark done (Renewed / Filed) and Liquidate.

Pop-ups: your own (lead owner; Super Admin for leads with no owner). Mark done and
Liquidate: the lead owner, the owner's manager or a Super Admin (requirements, Rights).
"""

import uuid

from fastapi import APIRouter, Request, Response, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.business import BusinessEntityOut, LeadRef, ReminderOut, SkipIn
from app.schemas.common import ErrorResponse
from app.schemas.users import UserRef
from app.services import business_service, compliance_service

router = APIRouter(tags=["business formation"], responses={403: {"model": ErrorResponse}})
VIEW = RequirePermission("business_formation", "view")
ERRORS = {404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}


@router.get("/me/reminders", response_model=list[ReminderOut], dependencies=[VIEW])
async def my_reminders(current: CurrentUserDep, session: DbSession) -> list[ReminderOut]:
    """Reminders waiting for you (not closed or snoozed), oldest due date first."""
    today = business_service.today_for(current)
    rows = await compliance_service.visible_reminders(session, current, pending_only=True)
    allowed: dict[uuid.UUID, bool] = {}
    skippers: dict[uuid.UUID, bool] = {}
    out = []
    for row in rows:
        if row.lead.id not in allowed:
            allowed[row.lead.id] = await compliance_service.can_act(session, current, row.lead)
            skippers[row.lead.id] = await compliance_service.can_skip(session, current, row.lead)
        out.append(
            ReminderOut(
                id=row.reminder.id,
                cycle_id=row.event.id,
                obligation=row.event.kind,  # type: ignore[arg-type]
                phase=row.reminder.phase,
                phase_label=compliance_service.PHASE_LABEL.get(
                    row.reminder.phase, row.reminder.phase
                ),
                due_date=row.event.due_date,
                days_left=(row.event.due_date - today).days,
                company_id=row.entity.id,
                company_name=row.entity.company_name,
                jurisdiction_name=row.entity.jurisdiction_name,
                lead=LeadRef(
                    id=row.lead.id,
                    full_name=row.lead.full_name,
                    owner=UserRef.model_validate(row.lead.owner) if row.lead.owner else None,
                ),
                done_label=compliance_service.DONE_LABEL[row.event.kind],
                can_act=allowed[row.lead.id],
                can_skip=skippers[row.lead.id],
                escalated=row.reminder.phase == "escalated",
            )
        )
    return out


@router.post(
    "/me/reminders/{reminder_id}/acknowledge",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def acknowledge(
    reminder_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> Response:
    """Close this pop-up; the next phase still fires on its date."""
    await compliance_service.acknowledge(session, current, reminder_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/me/reminders/{reminder_id}/snooze",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def snooze(reminder_id: uuid.UUID, current: CurrentUserDep, session: DbSession) -> Response:
    """Remind me tomorrow (08:00 Dubai)."""
    await compliance_service.snooze(session, current, reminder_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/compliance-events/{cycle_id}/done",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def mark_done(
    cycle_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Renewed / Filed: close this cycle and schedule the next one."""
    event = await compliance_service.mark_done(session, current, cycle_id)
    return await business_service.one(session, current, event.entity_id)


@router.post(
    "/business-entities/{entity_id}/liquidate",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def liquidate(
    entity_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Mark the company liquidated: no renewal, CT or VAT reminder fires for it again."""
    await compliance_service.liquidate(session, request, current, entity_id)
    return await business_service.one(session, current, entity_id)


@router.post(
    "/compliance-events/{cycle_id}/skip",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def skip(
    cycle_id: uuid.UUID, body: SkipIn, request: Request, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Skip this cycle (owner's manager or Super Admin; reason required). The next is scheduled."""
    event = await compliance_service.skip(session, request, current, cycle_id, body.reason)
    return await business_service.one(session, current, event.entity_id)


@router.post(
    "/compliance-events/{cycle_id}/reopen",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def reopen_cycle(
    cycle_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Super Admin: reopen a done or skipped renewal / filing (its next cycle is removed)."""
    event = await compliance_service.reopen_cycle(session, request, current, cycle_id)
    return await business_service.one(session, current, event.entity_id)


@router.post(
    "/business-entities/{entity_id}/reopen",
    response_model=BusinessEntityOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def reopen_company(
    entity_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> BusinessEntityOut:
    """Super Admin: undo a liquidation; reminders start again from the company's dates."""
    await compliance_service.reopen_company(session, request, current, entity_id)
    return await business_service.one(session, current, entity_id)
