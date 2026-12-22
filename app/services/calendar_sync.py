"""Lead follow-ups on Google Calendar (decided 22 Dec 2026, migration 0041).

Each lead follow-up (call back, email, WhatsApp, text, meeting) becomes an event in the
"CRM follow-ups" calendar of the connected Workspace account, with the assignee as a
guest, so it shows in their own calendar. What changes the event:

* created: the event is added;
* rescheduled: it moves;
* reassigned (or the lead changes owner): the guest changes;
* the lead is renamed: the title follows;
* the lead is deleted: the event is removed.

Completing or reopening a task leaves the event alone (staff update the CRM themselves).
Processing-file and Business Formation tasks never go to the calendar.

A change only *flags* the task (``calendar_sync_needed``). After the request commits it
tries straight away, for a few seconds at most; the 5-minute ``push`` job retries what
is left, up to :data:`MAX_ATTEMPTS` times per change. Google failing never fails the
request. The event ID is the task's ID, so a retry can't create a second event.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, invalid
from app.integrations.google_calendar import (
    CALENDAR_NAME,
    SCOPE,
    CalendarError,
    CalendarNotConfiguredError,
    EventData,
    EventExistsError,
    EventGoneError,
    get_calendar,
)
from app.models.identity import User
from app.models.leads import Task
from app.models.organization import Organization
from app.repositories.audit_repository import add_audit_log
from app.schemas.integrations import CalendarStatusOut, CalendarTestOut
from app.schemas.users import UserRef
from app.services.access import CurrentUser

log = logging.getLogger(__name__)

SETTINGS_KEY = "google_calendar"
FOLLOW_UP_TYPES = ("call_back", "send_email", "send_whatsapp", "send_text", "meeting")
LABELS = {
    "call_back": "Call back",
    "send_email": "Email",
    "send_whatsapp": "WhatsApp",
    "send_text": "Text",
    "meeting": "Meeting",
}
MINUTES = {"meeting": 30}  # everything else: 15
MAX_ATTEMPTS = 10
INLINE_SECONDS = 8.0
INLINE_TASKS = 20
JOB_SECONDS = 45.0


@dataclass
class CalendarConfig:
    """The connected Workspace account and its follow-ups calendar."""

    account: str
    calendar_id: str
    notify: bool
    time_zone: str


def read_config(org: Organization | None) -> CalendarConfig | None:
    """The organisation's calendar connection, or None when not connected."""
    stored = ((org.settings or {}) if org else {}).get(SETTINGS_KEY) or {}
    if not stored.get("account") or not stored.get("calendar_id") or stored.get("off"):
        return None
    return CalendarConfig(
        account=stored["account"],
        calendar_id=stored["calendar_id"],
        notify=bool(stored.get("notify")),
        time_zone=org.timezone if org else "Asia/Dubai",
    )


async def _config(session: AsyncSession, org_id: uuid.UUID) -> CalendarConfig | None:
    return read_config(await session.get(Organization, org_id))


def now_utc() -> datetime:
    """The current time (UTC)."""
    return datetime.now(UTC)


def event_id_for(task: Task) -> str:
    """The Google event ID: the task's ID (hex digits are valid Google event IDs)."""
    return task.id.hex


# --- Flagging (inside the caller's transaction) ---------------------------------------


def _flag_values() -> dict[str, object]:
    return {"calendar_sync_needed": True, "calendar_attempts": 0, "calendar_error": None}


async def mark_task(session: AsyncSession, task: Task) -> None:
    """Flag a lead follow-up whose event must be added or changed (new task, rescheduled)."""
    if task.lead_id is None or task.type not in FOLLOW_UP_TYPES:
        return
    if task.calendar_event_id is None and await _config(session, task.organization_id) is None:
        return  # not connected: nothing to do (connecting picks up open follow-ups)
    task.calendar_sync_needed = True
    task.calendar_attempts = 0
    task.calendar_error = None


async def mark_open_tasks(session: AsyncSession, org_id: uuid.UUID, lead_id: uuid.UUID) -> None:
    """Flag a lead's open follow-ups (the lead changed owner: the guest changes)."""
    connected = await _config(session, org_id) is not None
    query = update(Task).where(
        Task.lead_id == lead_id,
        Task.completed_at.is_(None),
        Task.type.in_(FOLLOW_UP_TYPES),
    )
    if not connected:
        query = query.where(Task.calendar_event_id.is_not(None))
    await session.execute(query.values(**_flag_values()))


async def mark_user_tasks(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    """Flag a person's open lead follow-ups (their email changed: new guest address).

    Returns whether anything may need sending (the calendar is connected).
    """
    connected = await _config(session, org_id) is not None
    query = update(Task).where(
        Task.organization_id == org_id,
        Task.assigned_to_user_id == user_id,
        Task.lead_id.is_not(None),
        Task.completed_at.is_(None),
        Task.type.in_(FOLLOW_UP_TYPES),
    )
    if not connected:
        query = query.where(Task.calendar_event_id.is_not(None))
    await session.execute(query.values(**_flag_values()))
    return connected


async def sync_user(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Try a person's flagged follow-ups straight away (the job sends the rest)."""
    lead_ids = list(
        await session.scalars(
            select(Task.lead_id)
            .where(
                Task.organization_id == org_id,
                Task.assigned_to_user_id == user_id,
                Task.calendar_sync_needed.is_(True),
            )
            .distinct()
        )
    )
    if lead_ids:
        await sync_now(session, org_id, lead_ids)


async def mark_lead_events(session: AsyncSession, lead_ids: list[uuid.UUID]) -> None:
    """Flag the follow-ups of these leads that have an event (lead renamed or deleted)."""
    if not lead_ids:
        return
    await session.execute(
        update(Task)
        .where(Task.lead_id.in_(lead_ids), Task.calendar_event_id.is_not(None))
        .values(**_flag_values())
    )


# --- Syncing ----------------------------------------------------------------------------


def _event(task: Task, config: CalendarConfig) -> EventData:
    assert task.lead is not None
    guest = task.assignee.email if task.assignee else None
    if guest and guest.lower() == config.account.lower():
        guest = None  # the Super Admin's own follow-ups: already in their calendar
    link = f"{get_settings().public_web_url.rstrip('/')}/leads?lead={task.lead.id}"
    return EventData(
        summary=f"{LABELS.get(task.type, 'Follow-up')}: {task.lead.full_name}",
        description=f"Follow-up from TEG CRM.\nOpen the lead: {link}",
        start=task.due_at,
        end=task.due_at + timedelta(minutes=MINUTES.get(task.type, 15)),
        time_zone=config.time_zone,
        guest=guest,
        private={"teg_task_id": str(task.id)},
    )


def _wanted(task: Task) -> bool:
    return (
        task.lead is not None
        and task.lead.deleted_at is None
        and task.type in FOLLOW_UP_TYPES
        and task.assignee is not None
        and bool(task.assignee.email)
    )


async def _apply(task: Task, config: CalendarConfig) -> None:
    """Make Google match the task (raises CalendarError)."""
    client = get_calendar()
    account, calendar_id, notify = config.account, config.calendar_id, config.notify
    if not _wanted(task):
        if task.calendar_event_id:
            await client.delete_event(account, calendar_id, task.calendar_event_id, notify)
            task.calendar_event_id = None
        return
    event = _event(task, config)
    event_id = task.calendar_event_id or event_id_for(task)
    if task.calendar_event_id:
        try:
            await client.update_event(account, calendar_id, event_id, event, notify)
            return
        except EventGoneError:
            pass  # deleted for good, or a new calendar since: add it again
    try:
        task.calendar_event_id = await client.insert_event(
            account, calendar_id, event, notify, event_id=event_id
        )
    except EventExistsError:  # added before the ID was saved, or deleted in Google
        await client.update_event(account, calendar_id, event_id, event, notify)
        task.calendar_event_id = event_id


async def _sync_one(session: AsyncSession, task: Task, config: CalendarConfig) -> bool:
    try:
        await _apply(task, config)
    except CalendarError as exc:
        task.calendar_attempts = (task.calendar_attempts or 0) + 1
        task.calendar_error = str(exc)[:300]
        await session.commit()
        log.warning("calendar sync failed for task %s: %s", task.id, exc)
        return False
    task.calendar_sync_needed = False
    task.calendar_attempts = 0
    task.calendar_error = None
    task.calendar_synced_at = now_utc()
    await session.commit()
    return True


def _pending(org_id: uuid.UUID):  # noqa: ANN202 - a Select
    return (
        select(Task)
        .where(
            Task.organization_id == org_id,
            Task.calendar_sync_needed.is_(True),
            Task.calendar_attempts < MAX_ATTEMPTS,
        )
        .order_by(Task.due_at)
        .execution_options(populate_existing=True)
    )


async def _run(
    session: AsyncSession,
    org_id: uuid.UUID,
    lead_ids: list[uuid.UUID] | None,
    limit: int,
) -> dict[str, int]:
    config = await _config(session, org_id)
    done = {"synced": 0, "failed": 0}
    if config is None:
        return done
    query = _pending(org_id).limit(limit)
    if lead_ids is not None:
        query = query.where(Task.lead_id.in_(lead_ids))
    tasks = list((await session.scalars(query)).unique())
    for task in tasks:
        if await _sync_one(session, task, config):
            done["synced"] += 1
        else:
            done["failed"] += 1
    return done


async def _rollback(session: AsyncSession) -> None:
    try:
        await session.rollback()
    except Exception:  # noqa: BLE001 - cleaning up after a failure must not fail too
        log.exception("calendar sync: rollback failed")


async def sync_now(
    session: AsyncSession, org_id: uuid.UUID, lead_ids: list[uuid.UUID] | None = None
) -> None:
    """Try the flagged follow-ups straight away (after the caller committed).

    Never raises and gives up after a few seconds: the job retries what is left.
    """
    try:
        async with asyncio.timeout(INLINE_SECONDS):
            await _run(session, org_id, lead_ids, INLINE_TASKS)
    except TimeoutError:
        await _rollback(session)
    except Exception:  # noqa: BLE001 - the calendar must never break the CRM
        log.exception("calendar sync failed")
        await _rollback(session)


async def run_job(session: AsyncSession) -> dict[str, object]:
    """Retry flagged follow-ups for every connected organisation (5-minute job)."""
    results: dict[str, object] = {}
    org_ids = list(
        await session.scalars(
            select(Task.organization_id)
            .where(Task.calendar_sync_needed.is_(True), Task.calendar_attempts < MAX_ATTEMPTS)
            .distinct()
        )
    )
    for org_id in org_ids:
        try:
            async with asyncio.timeout(JOB_SECONDS):
                results[str(org_id)] = await _run(session, org_id, None, 200)
        except TimeoutError:
            await _rollback(session)
            results[str(org_id)] = {"error": "timed out; continues next run"}
        except Exception as exc:  # noqa: BLE001
            log.exception("calendar job failed for %s", org_id)
            await _rollback(session)
            results[str(org_id)] = {"error": str(exc)[:200]}
    return results


# --- Settings › Integrations ------------------------------------------------------------

ACCOUNT_INVALID = AppError(
    422, "invalid_account", "Enter the Google Workspace address, like name@tegconsultancy.com."
)


def _not_configured(exc: CalendarNotConfiguredError) -> AppError:
    return AppError(503, "calendar_not_configured", str(exc))


def _refused(exc: CalendarError) -> AppError:
    return AppError(422, "calendar_refused", str(exc))


async def status(session: AsyncSession, current: CurrentUser) -> CalendarStatusOut:
    """The card on Settings › Integrations."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    stored = (org.settings or {}).get(SETTINGS_KEY) or {}
    config = read_config(org)
    try:
        client = get_calendar()
        client_id, service_account, configured = client.client_id, client.service_account, True
    except CalendarNotConfiguredError:
        client_id, service_account, configured = None, None, False
    project_id = None
    if service_account and service_account.endswith(".iam.gserviceaccount.com"):
        project_id = service_account.split("@", 1)[1].removesuffix(".iam.gserviceaccount.com")
    counts = (
        await session.execute(
            select(
                func.count().filter(Task.calendar_sync_needed.is_(True)),
                func.count().filter(
                    Task.calendar_sync_needed.is_(True), Task.calendar_error.is_not(None)
                ),
                func.count().filter(Task.calendar_event_id.is_not(None)),
            ).where(Task.organization_id == org.id)
        )
    ).one()
    last_error = await session.scalar(
        select(Task.calendar_error)
        .where(
            Task.organization_id == org.id,
            Task.calendar_sync_needed.is_(True),
            Task.calendar_error.is_not(None),
        )
        .order_by(Task.updated_at.desc())
        .limit(1)
    )
    no_email = (
        await session.scalars(
            select(User)
            .where(
                User.organization_id == org.id,
                User.status == "active",
                User.is_assignable.is_(True),
                or_(User.email.is_(None), User.email == ""),
            )
            .order_by(User.full_name)
        )
    ).unique()
    connected_by = (
        await session.get(User, uuid.UUID(stored["connected_by"]))
        if stored.get("connected_by")
        else None
    )
    return CalendarStatusOut(
        configured=configured,
        connected=config is not None,
        account=config.account if config else None,
        calendar_name=CALENDAR_NAME,
        notify=config.notify if config else False,
        connected_at=stored.get("connected_at") if config else None,
        connected_by=UserRef.model_validate(connected_by) if connected_by else None,
        client_id=client_id,
        service_account=service_account,
        project_id=project_id,
        scope=SCOPE,
        pending=counts[0],
        failing=counts[1],
        on_calendar=counts[2],
        last_error=last_error,
        users_without_email=[UserRef.model_validate(user) for user in no_email],
    )


async def connect(
    session: AsyncSession, request: Request, current: CurrentUser, account: str, notify: bool
) -> CalendarStatusOut:
    """Check the delegation by opening (or making) the follow-ups calendar, then save.

    Open follow-ups from yesterday on are flagged so they reach the calendar too.
    """
    account = account.strip().lower()
    if "@" not in account or " " in account or account.startswith("@"):
        raise ACCOUNT_INVALID
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    try:
        client = get_calendar()
    except CalendarNotConfiguredError as exc:
        raise _not_configured(exc) from exc
    stored = dict((org.settings or {}).get(SETTINGS_KEY) or {})
    calendar_id: str | None = None
    try:
        if stored.get("account") == account and stored.get("calendar_id"):
            if await client.calendar_exists(account, stored["calendar_id"]):
                calendar_id = stored["calendar_id"]
        if calendar_id is None:
            calendar_id = await client.create_calendar(account, CALENDAR_NAME, org.timezone)
    except CalendarError as exc:
        raise _refused(exc) from exc
    moved = calendar_id != stored.get("calendar_id")
    settings = dict(org.settings or {})
    settings[SETTINGS_KEY] = {
        "account": account,
        "calendar_id": calendar_id,
        "notify": notify,
        "connected_at": now_utc().isoformat(),
        "connected_by": str(current.user.id),
    }
    org.settings = settings  # reassign so SQLAlchemy sees the JSON change
    if moved:  # a new calendar: events in the old one are left there
        await session.execute(
            update(Task).where(Task.organization_id == org.id).values(calendar_event_id=None)
        )
    await session.execute(
        update(Task)
        .where(
            Task.organization_id == org.id,
            Task.lead_id.is_not(None),
            Task.type.in_(FOLLOW_UP_TYPES),
            Task.completed_at.is_(None),
            Task.due_at >= now_utc() - timedelta(days=1),
        )
        .values(**_flag_values())
    )
    add_audit_log(
        session,
        organization_id=org.id,
        actor_user_id=current.user.id,
        entity_type="integration",
        entity_id="google_calendar",
        action="connect",
        changes={"account": [stored.get("account"), account], "notify": [None, notify]},
        request=request,
    )
    await session.commit()
    await sync_now(session, org.id)
    return await status(session, current)


async def set_notify(
    session: AsyncSession, request: Request, current: CurrentUser, notify: bool
) -> CalendarStatusOut:
    """Whether guests also get an invitation email."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    stored = dict((org.settings or {}).get(SETTINGS_KEY) or {})
    if read_config(org) is None:
        raise invalid("not_connected", "Connect Google Calendar first.")
    if bool(stored.get("notify")) != notify:
        add_audit_log(
            session,
            organization_id=org.id,
            actor_user_id=current.user.id,
            entity_type="integration",
            entity_id="google_calendar",
            action="update",
            changes={"notify": [bool(stored.get("notify")), notify]},
            request=request,
        )
        stored["notify"] = notify
        org.settings = {**(org.settings or {}), SETTINGS_KEY: stored}
        await session.commit()
    return await status(session, current)


async def disconnect(
    session: AsyncSession, request: Request, current: CurrentUser
) -> CalendarStatusOut:
    """Stop sending follow-ups. Events already in Google stay there."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    stored = dict((org.settings or {}).get(SETTINGS_KEY) or {})
    if stored and not stored.get("off"):
        stored["off"] = True  # the account and calendar are kept, to reuse on reconnecting
        org.settings = {**(org.settings or {}), SETTINGS_KEY: stored}
        await session.execute(
            update(Task)
            .where(Task.organization_id == org.id, Task.calendar_sync_needed.is_(True))
            .values(calendar_sync_needed=False, calendar_attempts=0, calendar_error=None)
        )
        add_audit_log(
            session,
            organization_id=org.id,
            actor_user_id=current.user.id,
            entity_type="integration",
            entity_id="google_calendar",
            action="disconnect",
            changes={"account": [stored.get("account"), None]},
            request=request,
        )
        await session.commit()
    return await status(session, current)


async def send_test(session: AsyncSession, current: CurrentUser) -> CalendarTestOut:
    """Put a test event an hour from now, with the signed-in person as the guest."""
    config = await _config(session, current.organization_id)
    if config is None:
        raise invalid("not_connected", "Connect Google Calendar first.")
    email = current.user.email
    guest = email if email and email.lower() != config.account.lower() else None
    start = (now_utc() + timedelta(hours=1)).replace(second=0, microsecond=0)
    try:
        await get_calendar().insert_event(
            config.account,
            config.calendar_id,
            EventData(
                summary="TEG CRM test event",
                description="Sent from Settings › Integrations to check Google Calendar. "
                "You can delete it.",
                start=start,
                end=start + timedelta(minutes=15),
                time_zone=config.time_zone,
                guest=guest,
            ),
            config.notify,
        )
    except CalendarNotConfiguredError as exc:
        raise _not_configured(exc) from exc
    except CalendarError as exc:
        raise _refused(exc) from exc
    at = start.astimezone(ZoneInfo(config.time_zone)).strftime("%H:%M")
    if guest:
        message = (
            f"Test event added for {at} with {guest} as the guest. Check that calendar; "
            "if it isn't there, open Google Calendar › Settings › Event settings › "
            "Add invitations to my calendar and choose From everyone."
        )
    else:
        message = (
            f"Test event added to the {CALENDAR_NAME} calendar of {config.account}. Add a "
            "different email to your CRM profile to test the guest invitation."
        )
    return CalendarTestOut(message=message, guest=guest, start=start)
