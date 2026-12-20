"""Phone notifications for the bell: new leads at once, task reminders by the job, mute kinds."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from app.integrations import push as push_module
from app.models.leads import Task
from app.models.processing import PushSubscription
from app.services import bell_push
from app.services.intake_service import now_utc
from tests.test_processing_p1_api import sign_in


async def new_lead(client) -> str:
    made = await client.post(
        "/api/v1/leads",
        json={"first_name": "Push", "last_name": uuid.uuid4().hex[:6], "phone": "+971501234567"},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def give(client, lead_id: str, user) -> None:
    moved = await client.patch(
        f"/api/v1/leads/{lead_id}/owner", json={"owner_user_id": str(user.id)}
    )
    assert moved.status_code == 200, moved.text


async def due_task(client, factory, lead_id: str, user, minutes_ago: int) -> None:
    made = await client.post(
        f"/api/v1/leads/{lead_id}/tasks",
        json={
            "type": "call_back",
            "due_at": (now_utc() + timedelta(hours=1)).isoformat(),
            "assigned_to_user_id": str(user.id),
        },
    )
    assert made.status_code == 201, made.text
    async with factory() as session:
        await session.execute(
            update(Task)
            .where(Task.id == uuid.UUID(made.json()["id"]))
            .values(due_at=now_utc() - timedelta(minutes=minutes_ago))
        )
        await session.commit()


async def run_job(factory) -> dict:
    async with factory() as session:
        return await bell_push.run_job(session)


@pytest.mark.anyio
@pytest.mark.live_db
async def test_new_leads_and_task_reminders_on_phones(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    agent = await make_user("agent")
    fake = push_module.FakePush()
    push_module.use_push(fake)
    try:
        await sign_in(client, agent)
        endpoint = f"https://push.example/{uuid.uuid4().hex}"
        sub = await client.post(
            "/api/v1/me/push-subscriptions",
            json={"endpoint": endpoint, "p256dh": "p" * 20, "auth": "a" * 10},
        )
        assert sub.status_code == 200 and sub.json()["push_muted"] == [], sub.text
        async with db_session_factory() as session:  # switched on an hour ago
            await session.execute(
                update(PushSubscription)
                .where(PushSubscription.endpoint == endpoint)
                .values(created_at=now_utc() - timedelta(hours=1))
            )
            await session.commit()

        def mine() -> list[dict[str, str]]:
            return [p for e, p in fake.sent if e == endpoint]

        # A lead given to the agent reaches their phone straight away, once.
        await sign_in(client, admin)
        lead_id = await new_lead(client)
        await give(client, lead_id, agent)
        assert [(p["title"], p["url"]) for p in mine()] == [
            ("New lead assigned to you", f"/leads?lead={lead_id}")
        ]
        await run_job(db_session_factory)
        assert len(mine()) == 1

        # A task falling due is sent by the job, once; one overdue for hours isn't replayed.
        await due_task(client, db_session_factory, lead_id, agent, minutes_ago=1)
        await due_task(client, db_session_factory, lead_id, agent, minutes_ago=180)
        result = await run_job(db_session_factory)
        assert result["pushes"] == 1
        assert [p["title"] for p in mine()][1:] == ["Task due now"]
        await run_job(db_session_factory)
        assert len(mine()) == 2

        # The agent mutes task reminders and new leads; nothing more arrives.
        await sign_in(client, agent)
        saved = await client.put(
            "/api/v1/me/alert-settings", json={"push_muted": ["tasks", "leads", "tasks"]}
        )
        assert saved.status_code == 200 and saved.json()["push_muted"] == ["leads", "tasks"]
        assert saved.json()["email"] is False
        await sign_in(client, admin)
        await due_task(client, db_session_factory, lead_id, agent, minutes_ago=2)
        await give(client, await new_lead(client), agent)
        await run_job(db_session_factory)
        assert len(mine()) == 2

        # Leads back on: the lead given while muted arrives with the next run.
        await sign_in(client, agent)
        await client.put("/api/v1/me/alert-settings", json={"push_muted": ["tasks"]})
        await run_job(db_session_factory)
        assert [p["title"] for p in mine()][2:] == ["New lead assigned to you"]
    finally:
        push_module.use_push(None)
