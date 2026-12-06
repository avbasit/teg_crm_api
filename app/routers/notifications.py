"""`/notifications`: the bell in the top bar (every signed-in user, their own items only)."""

from dataclasses import asdict

from fastapi import APIRouter, Response, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep
from app.schemas.common import ErrorResponse
from app.schemas.notifications import MarkRead, NotificationFeed, NotificationOut
from app.services import notification_service

router = APIRouter(
    prefix="/notifications", tags=["notifications"], responses={401: {"model": ErrorResponse}}
)


@router.get("", response_model=NotificationFeed)
async def list_notifications(current: CurrentUserDep, session: DbSession) -> NotificationFeed:
    """Your bell: the last 7 days, newest first.

    New leads assigned to you, duplicates routed back to you, tasks due now or overdue,
    and (if you can see Unassigned) leads waiting there. The web app checks every minute.
    """
    unread, items = await notification_service.feed(session, current)
    return NotificationFeed(
        unread=unread, items=[NotificationOut(**asdict(item)) for item in items]
    )


@router.post("/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(body: MarkRead, current: CurrentUserDep, session: DbSession) -> Response:
    """Mark the given items read, or everything (no keys)."""
    await notification_service.mark_read(session, current, body.keys)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
