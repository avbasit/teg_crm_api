"""Lead follow-ups on Google Calendar (migration 0041), against the in-memory calendar."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.integrations import google_calendar
from app.models.identity import User
from app.models.leads import Task
from app.services import calendar_sync
from app.services.intake_service import now_utc
from tests.test_processing_p1_api import sign_in

ACCOUNT = "boss@tegconsultancy.com"


async def set_email(factory, user, email: str | None) -> None:
    async with factory() as session:
        await session.execute(update(User).where(User.id == user.id).values(email=email))
        await session.commit()


async def new_lead(client, first: str = "Ahmed") -> str:
    made = await client.post(
        "/api/v1/leads",
        json={"first_name": first, "last_name": "Khan", "phone": "+971501234567"},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def add_task(client, lead_id: str, user, type_: str = "call_back", hours: int = 2) -> dict:
    made = await client.post(
        f"/api/v1/leads/{lead_id}/tasks",
        json={
            "type": type_,
            "due_at": (now_utc() + timedelta(hours=hours)).isoformat(),
            "assigned_to_user_id": str(user.id),
        },
    )
    assert made.status_code == 201, made.text
    return made.json()


def event_of(fake: google_calendar.FakeCalendar, task_id: str):
    held = fake.events.get(uuid.UUID(task_id).hex)
    return held[1] if held else None


@pytest.mark.anyio
@pytest.mark.live_db
async def test_follow_ups_reach_the_assignees_calendar(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    agent = await make_user("agent")
    other = await make_user("agent")
    await set_email(db_session_factory, admin, ACCOUNT)
    await set_email(db_session_factory, agent, "agent.one@gmail.com")
    await set_email(db_session_factory, other, "agent.two@gmail.com")
    fake = google_calendar.FakeCalendar()
    google_calendar.use_calendar(fake)
    try:
        await sign_in(client, admin)
        # Before connecting, follow-ups stay off the calendar.
        lead_id = await new_lead(client)
        early = await add_task(client, lead_id, agent, hours=5)
        assert early["on_calendar"] is False and fake.events == {}

        card = (await client.get("/api/v1/integrations/google-calendar")).json()
        assert card["connected"] is False and card["client_id"] and card["configured"]
        assert "calendar" in card["scope"]
        assert card["service_account"].endswith(".iam.gserviceaccount.com")
        assert card["project_id"] == "example-project"

        bad = await client.put(
            "/api/v1/integrations/google-calendar", json={"account": "not an email"}
        )
        assert bad.status_code == 422, bad.text

        # Connecting makes the calendar and picks up the open follow-up.
        connected = await client.put(
            "/api/v1/integrations/google-calendar", json={"account": ACCOUNT.upper()}
        )
        assert connected.status_code == 200, connected.text
        async with db_session_factory() as session:  # other open follow-ups in the test data
            await calendar_sync.run_job(session)
        card = (await client.get("/api/v1/integrations/google-calendar")).json()
        assert card["connected"] and card["account"] == ACCOUNT and card["on_calendar"] >= 1
        assert list(fake.calendars.values()) == [(ACCOUNT, "CRM follow-ups")]
        event = event_of(fake, early["id"])
        assert event and event.summary == "Call back: Ahmed Khan"
        assert event.guest == "agent.one@gmail.com" and event.time_zone == "Asia/Dubai"
        assert f"/leads?lead={lead_id}" in event.description
        assert event.end - event.start == timedelta(minutes=15)

        # A new follow-up goes straight in (a meeting lasts 30 minutes).
        meeting = await add_task(client, lead_id, agent, "meeting", hours=3)
        assert meeting["on_calendar"] is True and meeting["calendar_error"] is None
        assert event_of(fake, meeting["id"]).end - event_of(fake, meeting["id"]).start == (
            timedelta(minutes=30)
        )

        # Logging an activity with a follow-up does too.
        logged = await client.post(
            f"/api/v1/leads/{lead_id}/activities",
            json={
                "type": "call",
                "outcome": "did_not_respond",
                "follow_up": {
                    "type": "send_whatsapp",
                    "due_at": (now_utc() + timedelta(days=1)).isoformat(),
                },
            },
        )
        assert logged.status_code in (200, 201), logged.text
        assert any(e.summary == "WhatsApp: Ahmed Khan" for _, e in fake.events.values())

        # Rescheduling moves the event; completing leaves it alone.
        new_due = (now_utc() + timedelta(days=2)).replace(microsecond=0)
        moved = await client.patch(
            f"/api/v1/tasks/{early['id']}", json={"due_at": new_due.isoformat()}
        )
        assert moved.status_code == 200, moved.text
        assert event_of(fake, early["id"]).start == new_due
        done = await client.patch(f"/api/v1/tasks/{early['id']}", json={"completed": True})
        assert done.status_code == 200 and done.json()["on_calendar"] is True
        assert event_of(fake, early["id"]) is not None

        # Renaming the lead renames the events.
        renamed = await client.patch(f"/api/v1/leads/{lead_id}", json={"first_name": "Ali"})
        assert renamed.status_code == 200, renamed.text
        assert event_of(fake, meeting["id"]).summary == "Meeting: Ali Khan"

        # A new owner: open follow-ups change guest (the completed one keeps its guest).
        owner = await client.patch(
            f"/api/v1/leads/{lead_id}/owner", json={"owner_user_id": str(other.id)}
        )
        assert owner.status_code == 200, owner.text
        assert event_of(fake, meeting["id"]).guest == "agent.two@gmail.com"
        assert event_of(fake, early["id"]).guest == "agent.one@gmail.com"

        # The Super Admin's own follow-ups have no guest (already their calendar).
        mine = await add_task(client, lead_id, admin)
        assert event_of(fake, mine["id"]).guest is None

        # Someone without an email: no event, and the card names them.
        await set_email(db_session_factory, other, None)
        nobody = await add_task(client, lead_id, other)
        assert nobody["on_calendar"] is False and event_of(fake, nobody["id"]) is None
        card = (await client.get("/api/v1/integrations/google-calendar")).json()
        assert str(other.id) in {u["id"] for u in card["users_without_email"]}

        # Adding their email (Users page) sends their open follow-ups.
        added = await client.patch(
            f"/api/v1/users/{other.id}", json={"email": "agent.two.new@gmail.com"}
        )
        assert added.status_code == 200, added.text
        assert event_of(fake, nobody["id"]).guest == "agent.two.new@gmail.com"
        assert event_of(fake, meeting["id"]).guest == "agent.two.new@gmail.com"

        # Processing-file style tasks never go: only follow-up types are flagged.
        async with db_session_factory() as session:
            task = await session.get(Task, uuid.UUID(meeting["id"]))
            task.type = "renewal"
            task.calendar_sync_needed = False
            await calendar_sync.mark_task(session, task)
            assert task.calendar_sync_needed is False
            await session.rollback()

        # Google failing never fails the request; the job retries later.
        fake.fail = "Google is down"
        failing = await add_task(client, lead_id, admin, hours=6)
        assert failing["on_calendar"] is False
        assert failing["calendar_error"] == "Google is down"
        card = (await client.get("/api/v1/integrations/google-calendar")).json()
        assert card["failing"] >= 1 and card["last_error"] == "Google is down"
        fake.fail = None
        async with db_session_factory() as session:
            results = await calendar_sync.run_job(session)
        assert any(r.get("synced", 0) >= 1 for r in results.values()), results
        assert event_of(fake, failing["id"]) is not None

        # An event added before its ID was saved isn't duplicated on the retry.
        async with db_session_factory() as session:
            task = await session.get(Task, uuid.UUID(failing["id"]))
            task.calendar_event_id = None
            task.calendar_sync_needed = True
            await session.commit()
            await calendar_sync.sync_now(session, task.organization_id)
        assert sum(1 for k in fake.events if k == uuid.UUID(failing["id"]).hex) == 1

        # Deleting the lead removes its events; one deleted in Google comes back on change.
        gone = await client.delete(f"/api/v1/leads/{lead_id}")
        assert gone.status_code in (200, 204), gone.text
        assert event_of(fake, meeting["id"]) is None and event_of(fake, mine["id"]) is None

        second = await new_lead(client, "Sara")
        task = await add_task(client, second, agent)
        await fake.delete_event(ACCOUNT, "x", uuid.UUID(task["id"]).hex, False)
        assert event_of(fake, task["id"]) is None
        later = (now_utc() + timedelta(days=3)).replace(microsecond=0)
        await client.patch(f"/api/v1/tasks/{task['id']}", json={"due_at": later.isoformat()})
        assert event_of(fake, task["id"]).start == later

        # Test event, invitation emails, then disconnect (events stay in Google).
        await set_email(db_session_factory, admin, "admin.personal@gmail.com")
        test = await client.post("/api/v1/integrations/google-calendar/test", json={})
        assert test.status_code == 200 and test.json()["guest"] == "admin.personal@gmail.com"
        notify = await client.patch("/api/v1/integrations/google-calendar", json={"notify": True})
        assert notify.status_code == 200 and notify.json()["notify"] is True
        off = await client.delete("/api/v1/integrations/google-calendar")
        assert off.status_code == 200 and off.json()["connected"] is False
        kept = len(fake.events)
        await add_task(client, second, agent)
        assert len(fake.events) == kept

        # Reconnecting the same account reuses the calendar.
        again = await client.put("/api/v1/integrations/google-calendar", json={"account": ACCOUNT})
        assert again.status_code == 200 and len(fake.calendars) == 1
    finally:
        google_calendar.use_calendar(None)


@pytest.mark.anyio
@pytest.mark.live_db
async def test_calendar_rights_and_refusals(client, make_user, db_session_factory):
    agent = await make_user("agent")
    admin = await make_user("super_admin")
    fake = google_calendar.FakeCalendar()
    google_calendar.use_calendar(fake)
    try:
        await sign_in(client, agent)
        denied = await client.put("/api/v1/integrations/google-calendar", json={"account": ACCOUNT})
        assert denied.status_code == 403, denied.text

        await sign_in(client, admin)
        not_yet = await client.post("/api/v1/integrations/google-calendar/test", json={})
        assert not_yet.status_code == 422, not_yet.text
        fake.fail = "Google refused: domain-wide delegation isn't set up"
        refused = await client.put(
            "/api/v1/integrations/google-calendar", json={"account": ACCOUNT}
        )
        assert refused.status_code == 422 and "delegation" in refused.text
        async with db_session_factory() as session:
            assert (
                await session.scalar(select(Task.id).where(Task.calendar_sync_needed.is_(True)))
                is None
            )
    finally:
        google_calendar.use_calendar(None)
