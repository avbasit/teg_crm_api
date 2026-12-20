"""Processing P4: alert rules, my alerts (acknowledge, snooze), At Risk, RFEs, phone alerts."""

import uuid

from fastapi import APIRouter, Request, Response, status

from app.core.config import get_settings
from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.integrations import push as push_module
from app.integrations.email import email_configured
from app.schemas.common import ErrorResponse
from app.schemas.processing import FileDetail, QueryIn, QueryUpdate
from app.schemas.processing_alerts import (
    AlertRules,
    AlertSettings,
    AlertSettingsIn,
    AtRiskItem,
    MyAlert,
    MyAlerts,
    PushSubscriptionIn,
    PushSubscriptionRemove,
    RiskReason,
    SnoozeIn,
)
from app.services import bell_push, processing_alerts, processing_service
from app.services.intake_service import now_utc
from app.services.processing_service import MENU

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
RULES = "settings.processing_alerts"
AT_RISK = "processing.at_risk"
ERRORS = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
EDIT = RequirePermission(MENU, "edit")


# --- Settings › Alert Rules --------------------------------------------------------------------


@router.get(
    "/settings/processing-alerts",
    response_model=AlertRules,
    dependencies=[RequirePermission(RULES, "view")],
)
async def rules(current: CurrentUserDep, session: DbSession) -> AlertRules:
    """The alert thresholds."""
    return AlertRules(**await processing_alerts.get_rules(session, current))


@router.put(
    "/settings/processing-alerts",
    response_model=AlertRules,
    responses=ERRORS,
    dependencies=[RequirePermission(RULES, "edit")],
)
async def save_rules(
    body: AlertRules, request: Request, current: CurrentUserDep, session: DbSession
) -> AlertRules:
    """Save the alert thresholds (Super Admin)."""
    return AlertRules(
        **await processing_alerts.save_rules(session, request, current, body.model_dump())
    )


# --- My alerts ---------------------------------------------------------------------------------


@router.get("/me/alerts", response_model=MyAlerts)
async def my_alerts(current: CurrentUserDep, session: DbSession) -> MyAlerts:
    """My open processing alerts (snoozed ones included, with their time), worst first."""
    rules = await processing_alerts.get_rules(session, current)
    return MyAlerts(
        alerts=[
            MyAlert(
                id=a.id,
                level=a.level or "info",  # type: ignore[arg-type]
                phase=a.phase,
                title=a.title or "",
                body=a.body or "",
                link=a.link,
                file_id=a.subject_id,
                escalated=a.escalation_step > 0,
                raised_at=a.released_at,  # type: ignore[arg-type]
                snoozed_until=a.snoozed_until,
                snooze_reason=a.snooze_reason,
            )
            for a in await processing_alerts.my_alerts(session, current)
        ],
        snooze_max_days=rules["snooze_max_days"] or 3,
    )


@router.post(
    "/me/alerts/{alert_id}/acknowledge", status_code=status.HTTP_204_NO_CONTENT, responses=ERRORS
)
async def acknowledge(
    alert_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Done with this alert."""
    await processing_alerts.acknowledge(session, request, current, alert_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/me/alerts/{alert_id}/snooze", status_code=status.HTTP_204_NO_CONTENT, responses=ERRORS
)
async def snooze(
    alert_id: uuid.UUID,
    body: SnoozeIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Hide this alert until a time (up to the rule's maximum), with a reason; logged."""
    await processing_alerts.snooze(session, request, current, alert_id, body.until, body.reason)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- At Risk -----------------------------------------------------------------------------------


@router.get(
    "/processing/at-risk",
    response_model=list[AtRiskItem],
    dependencies=[RequirePermission(AT_RISK, "view")],
)
async def at_risk(current: CurrentUserDep, session: DbSession) -> list[AtRiskItem]:
    """Open files with a stage running late or an open amber/red alert, worst first."""
    risks = await processing_alerts.at_risk(session, current)
    rows = await processing_service.list_items(session, [r.file for r in risks], now_utc())
    return [
        AtRiskItem(
            file=row,
            level=risk.level,  # type: ignore[arg-type]
            reasons=[RiskReason(level=lv, text=t) for lv, t in risk.reasons],  # type: ignore[arg-type]
        )
        for risk, row in zip(risks, rows, strict=True)
    ]


# --- Authority queries (RFEs) ------------------------------------------------------------------


@router.post(
    "/processing/files/{file_id}/queries",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def add_query(
    file_id: uuid.UUID, body: QueryIn, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """Log a request for evidence (or other query) from the authority."""
    return await processing_service.add_query(session, request, current, file_id, body)


@router.patch(
    "/processing/queries/{query_id}",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def update_query(
    query_id: uuid.UUID,
    body: QueryUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Change a query, or record the answer (date responded and outcome)."""
    return await processing_service.update_query(session, request, current, query_id, body)


@router.delete(
    "/processing/queries/{query_id}",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def remove_query(
    query_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """Remove a query logged by mistake."""
    return await processing_service.remove_query(session, request, current, query_id)


# --- Alert emails and phone notifications (per user) ------------------------------------------


async def _settings(current: CurrentUserDep, session: DbSession) -> AlertSettings:
    return AlertSettings(
        email=current.user.alert_email,
        email_available=email_configured(),
        push_available=push_module.push_available(),
        push_public_key=get_settings().vapid_public_key or None,
        push_devices=await processing_alerts.subscription_count(session, current),
        push_muted=[k for k in current.user.push_muted or [] if k in bell_push.PUSH_KINDS],
    )


@router.get("/me/alert-settings", response_model=AlertSettings)
async def alert_settings(current: CurrentUserDep, session: DbSession) -> AlertSettings:
    """Whether I get alert emails, and whether phone notifications can be switched on."""
    return await _settings(current, session)


@router.put("/me/alert-settings", response_model=AlertSettings)
async def save_alert_settings(
    body: AlertSettingsIn, current: CurrentUserDep, session: DbSession
) -> AlertSettings:
    """Turn alert emails on or off for me, and choose which phone notifications I get."""
    if body.email is not None:
        current.user.alert_email = body.email
    if body.push_muted is not None:
        current.user.push_muted = sorted(set(body.push_muted))
    await session.commit()
    return await _settings(current, session)


@router.post("/me/push-subscriptions", response_model=AlertSettings, responses=ERRORS)
async def subscribe(
    body: PushSubscriptionIn, request: Request, current: CurrentUserDep, session: DbSession
) -> AlertSettings:
    """Get my alerts on this browser or phone."""
    await processing_alerts.save_subscription(
        session, current, body.endpoint, body.p256dh, body.auth, request.headers.get("user-agent")
    )
    return await _settings(current, session)


@router.post("/me/push-subscriptions/remove", response_model=AlertSettings)
async def unsubscribe(
    body: PushSubscriptionRemove, current: CurrentUserDep, session: DbSession
) -> AlertSettings:
    """Stop alerts on this browser or phone."""
    await processing_alerts.remove_subscription(session, current, body.endpoint)
    return await _settings(current, session)


@router.post("/me/push-subscriptions/test", responses=ERRORS)
async def test_push(current: CurrentUserDep, session: DbSession) -> dict[str, int]:
    """Send a test notification to my browsers and phones."""
    return {"sent": await processing_alerts.test_push(session, current)}
