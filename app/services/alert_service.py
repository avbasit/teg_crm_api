"""One alert engine for every module: the bell, the pop-up queue and escalation.

An :class:`~app.models.business.Alert` is raised for one person and becomes visible when
it is *released*. The person can acknowledge it (closed) or snooze it (hidden until a
time). If it isn't dealt with, the module escalates it up the reporting line: the
person's manager (``Reports to``), or every Super Admin when there is none.

Business Formation reminders were the first alerts; processing files (SLA, documents,
RFEs, payments) use the same rows, rules and pop-ups from phase P4.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import invalid
from app.models.business import Alert
from app.models.identity import Role, User


def release(alert: Alert, recipient: uuid.UUID | None, now: datetime) -> None:
    """Show the alert to ``recipient`` (None: every Super Admin, where the module allows)."""
    alert.released_at, alert.recipient_user_id = now, recipient


def pending(now: datetime) -> Any:
    """SQL condition: released, not cancelled, not acknowledged and not snoozed."""
    return and_(
        Alert.released_at.is_not(None),
        Alert.cancelled_at.is_(None),
        Alert.acknowledged_at.is_(None),
        or_(Alert.snoozed_until.is_(None), Alert.snoozed_until <= now),
    )


def acknowledge(alert: Alert, now: datetime) -> None:
    """Close the alert for its recipient."""
    alert.acknowledged_at = now


def snooze(
    alert: Alert,
    until: datetime,
    now: datetime,
    *,
    reason: str | None = None,
    max_days: int | None = None,
    reason_required: bool = False,
) -> None:
    """Hide the alert until ``until``.

    Raises:
        AppError: past ``max_days``, or no reason where one is required.
    """
    if until <= now:
        raise invalid("snooze_past", "Choose a time in the future.")
    if max_days is not None and until > now + timedelta(days=max_days):
        raise invalid("snooze_too_long", f"An alert can be snoozed for up to {max_days} days.")
    reason = (reason or "").strip() or None
    if reason_required and reason is None:
        raise invalid("snooze_reason", "Give a reason for snoozing.")
    alert.snoozed_until, alert.snooze_reason = until, reason


async def super_admin_id(session: AsyncSession, organization_id: uuid.UUID) -> uuid.UUID | None:
    """The longest-serving active Super Admin (who gets alerts nobody else owns)."""
    return await session.scalar(
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .where(
            User.organization_id == organization_id,
            Role.key == "super_admin",
            User.status == "active",
        )
        .order_by(User.created_at)
        .limit(1)
    )


async def escalation_target(session: AsyncSession, user_id: uuid.UUID) -> uuid.UUID | None:
    """Who an alert for ``user_id`` escalates to: their active manager, else None.

    None means "every Super Admin" (the reporting line stops there).
    """
    user = await session.get(User, user_id)
    manager_id = user.reports_to_user_id if user else None
    if manager_id is None:
        return None
    manager = await session.get(User, manager_id)
    return manager_id if manager is not None and manager.status == "active" else None
