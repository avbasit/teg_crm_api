"""Phone and browser notifications for the bell: new leads, task reminders and other notices.

Processing alerts are pushed by :mod:`app.services.processing_alerts` (they can also go by
email). Everything else the bell shows is pushed from here:

- **right away** at the end of a request that assigned a lead to someone (the database
  session notes new lead assignments; see ``app.core.database``);
- **every 5 minutes** by ``/jobs/push``: task reminders as they fall due, leads waiting in
  Unassigned, compliance reminders, B2B and processing notices, and any lead the instant
  push missed.

Each item goes to a user once (``push_sent``), and only while it is unread. Only items from
the last 2 hours, and from after the user's first device was switched on, are sent, so
switching notifications on doesn't replay a week of history. Users can mute a kind in My
Account (``users.push_muted``).
"""

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import delete, event, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.integrations import push as push_module
from app.models.identity import User
from app.models.logs import JobRun
from app.models.processing import PushSent, PushSubscription
from app.services import notification_service
from app.services.access import CurrentUser, load_user_rights
from app.services.intake_service import now_utc

log = logging.getLogger(__name__)

PushKind = Literal["leads", "tasks", "processing", "updates"]
PUSH_KINDS: tuple[PushKind, ...] = ("leads", "tasks", "processing", "updates")
BELL_KINDS: frozenset[str] = frozenset({"leads", "tasks", "updates"})  # pushed from here
LOOKBACK = timedelta(hours=2)
KEEP = timedelta(days=8)
MAX_PER_RUN = 5
PENDING = "push_users"  # session.info key: users who were just given a lead


def kind_of(item: notification_service.Item) -> PushKind | None:
    """Which kind of notification a bell item is (None: not pushed from here)."""
    if item.key.startswith("pa:"):
        return None  # processing alerts: pushed when raised
    if item.kind in ("assigned", "duplicate", "unassigned"):
        return "leads"
    if item.kind in ("task", "compliance") or item.key.startswith("pt:"):
        return "tasks"
    return "updates"


def _link(item: notification_service.Item) -> str:
    if item.link:
        return item.link
    return f"/leads?lead={item.lead_id}" if item.lead_id else "/"


def messages_for(items: list[notification_service.Item]) -> list[dict[str, str]]:
    """Up to five messages; beyond that one summary pointing at the bell."""
    messages = [
        {"title": i.title, "body": i.body, "url": _link(i), "tag": i.key}
        for i in items[:MAX_PER_RUN]
    ]
    if len(items) > MAX_PER_RUN:
        rest = len(items) - MAX_PER_RUN
        messages.append(
            {
                "title": f"{rest} more notification{'s' if rest != 1 else ''}",
                "body": "Open TEG CRM to see them.",
                "url": "/",
                "tag": "more",
            }
        )
    return messages


async def send_all(
    session: AsyncSession,
    pusher: push_module.PushApi,
    devices: list[PushSubscription],
    messages: list[dict[str, str]],
) -> int:
    """Send messages to each device; forget devices the push service says are gone."""
    sent = 0
    for sub in devices:
        for message in messages:
            try:
                await pusher.send(push_module.Target(sub.endpoint, sub.p256dh, sub.auth), message)
                sent += 1
                sub.last_sent_at = now_utc()
            except push_module.PushGone:
                await session.delete(sub)
                break
            except Exception as exc:  # noqa: BLE001 - one failed device never stops the rest
                log.warning("Push to user %s failed: %s", sub.user_id, exc)
                break
    return sent


async def push_new(
    session: AsyncSession, user_ids: Iterable[uuid.UUID] | None = None
) -> dict[str, int]:
    """Push new bell items to everyone with a device switched on (or only ``user_ids``)."""
    pusher = push_module.get_push()
    if pusher is None:
        return {"users": 0, "pushes": 0}
    now = now_utc()
    query = (
        select(PushSubscription)
        .join(User, User.id == PushSubscription.user_id)
        .where(User.status == "active")
    )
    if user_ids is not None:
        wanted = list(set(user_ids))
        if not wanted:
            return {"users": 0, "pushes": 0}
        query = query.where(PushSubscription.user_id.in_(wanted))
    devices: dict[uuid.UUID, list[PushSubscription]] = defaultdict(list)
    for sub in (await session.scalars(query)).all():
        devices[sub.user_id].append(sub)

    users = pushes = 0
    for user_id, mine in devices.items():
        user = await session.get(User, user_id)
        muted = set(user.push_muted or []) if user else BELL_KINDS
        if user is None or BELL_KINDS <= muted:
            continue
        current = CurrentUser(user=user, session=None, rights=await load_user_rights(session, user))  # type: ignore[arg-type]
        _, items = await notification_service.feed(session, current)
        since = max(now - LOOKBACK, min(sub.created_at for sub in mine))
        fresh = [
            i
            for i in items
            if i.unread
            and since <= i.at <= now
            and (k := kind_of(i)) is not None
            and k not in muted
        ]
        if not fresh:
            continue
        claimed = set(
            (
                await session.scalars(
                    insert(PushSent)
                    .values([{"user_id": user_id, "key": i.key} for i in fresh])
                    .on_conflict_do_nothing()
                    .returning(PushSent.key)
                )
            ).all()
        )
        await session.commit()  # claimed before sending, so a parallel run doesn't send it too
        new = [i for i in fresh if i.key in claimed]
        if not new:
            continue
        users += 1
        pushes += await send_all(session, pusher, mine, messages_for(new))
        await session.commit()
    return {"users": users, "pushes": pushes}


async def run_job(session: AsyncSession) -> dict[str, Any]:
    """Every 5 minutes: push what's new, and forget sends older than 8 days."""
    run = JobRun(organization_id=None, job_name="bell_push", status="running")
    session.add(run)
    await session.commit()
    try:
        result: dict[str, Any] = dict(await push_new(session))
        removed = await session.execute(delete(PushSent).where(PushSent.sent_at < now_utc() - KEEP))
        result["forgotten"] = removed.rowcount  # type: ignore[attr-defined]
    except Exception as exc:
        await session.rollback()
        run.status, run.error, run.finished_at = "failed", str(exc)[:500], now_utc()
        session.add(run)
        await session.commit()
        raise
    run.status, run.items_processed = "succeeded", result["pushes"]
    run.meta, run.finished_at = result, now_utc()
    await session.commit()
    return result


def note_assignments(sync_session: Any, _flush_context: Any) -> None:
    """After a flush: remember who was just given a lead, to push to them at the end."""
    from app.models.leads import LeadAssignment  # noqa: PLC0415 - models load first

    for obj in sync_session.new:
        if isinstance(obj, LeadAssignment) and obj.to_user_id:
            sync_session.info.setdefault(PENDING, set()).add(obj.to_user_id)


async def push_pending(session: AsyncSession) -> None:
    """End of a request: push new leads to the people just given one (never fails the request)."""
    pending: set[uuid.UUID] = session.info.pop(PENDING, set())
    if not pending or push_module.get_push() is None:
        return
    try:
        await session.rollback()  # anything the route didn't commit is discarded anyway
        await push_new(session, pending)
    except Exception as exc:  # noqa: BLE001
        log.warning("Instant push failed: %s", exc)


event.listen(Session, "after_flush", note_assignments)
