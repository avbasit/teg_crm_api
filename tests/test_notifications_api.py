"""The notification bell: assigned, duplicate, task due/overdue, unassigned (managers)."""

import random
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    client.cookies.clear()
    response = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def phone() -> str:
    return f"+92398{random.randint(1_000_000, 9_999_999)}"


async def website_campaign(client, agents):
    made = await client.post(
        "/api/v1/campaigns",
        json={"name": f"Bell test {random.randint(1, 10**6)}", "campaign_type": "website",
              "agents": [{"user_id": str(a.id)} for a in agents]},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    campaign = made.json()
    key = await client.post(
        f"/api/v1/campaigns/{campaign['id']}/api-keys", json={"name": "Website"}
    )
    return campaign, key.json()["key"]


async def send_lead(client, key, number):
    sent = await client.post(
        "/api/v1/intake/leads",
        json={"name": "Bell Lead", "phone": number},
        headers={"X-Api-Key": key},
    )
    assert sent.status_code in (200, 201), sent.text


async def bell(client):
    response = await client.get("/api/v1/notifications")
    assert response.status_code == 200, response.text
    return response.json()


async def test_new_lead_duplicate_and_reading(client, make_user):
    agent = await make_user("agent")
    await sign_in(client, await make_user("administrator"))
    campaign, key = await website_campaign(client, [agent])
    number = phone()
    await send_lead(client, key, number)
    await send_lead(client, key, number)  # same person again: back to the same agent

    await sign_in(client, agent)
    feed = await bell(client)
    # Both arrive in one test transaction (same timestamp), so compare by kind, not order.
    by_kind = {item["kind"]: item for item in feed["items"]}
    assert sorted(by_kind) == ["assigned", "duplicate"] and feed["unread"] == 2
    assert by_kind["assigned"]["title"] == "New lead assigned to you"
    assert by_kind["duplicate"]["title"] == "Duplicate lead came back to you"
    assert campaign["name"] in by_kind["assigned"]["body"]

    opened = by_kind["duplicate"]["key"]
    assert (
        await client.post("/api/v1/notifications/read", json={"keys": [opened]})
    ).status_code == 204
    after = await bell(client)
    assert after["unread"] == 1
    assert {i["key"]: i["unread"] for i in after["items"]} == {
        opened: False,
        by_kind["assigned"]["key"]: True,
    }
    await client.post("/api/v1/notifications/read", json={})
    assert (await bell(client))["unread"] == 0
    # (A lead arriving after "mark all read" is unread again; one test transaction can't
    # show that, because the database clock stands still inside it.)


async def test_tasks_due_now_and_overdue(client, make_user):
    agent = await make_user("agent")
    await sign_in(client, await make_user("administrator"))
    _, key = await website_campaign(client, [agent])
    await send_lead(client, key, phone())

    await sign_in(client, agent)
    lead_id = (await bell(client))["items"][0]["lead_id"]
    now = datetime.now(UTC)
    for minutes in (5, 180, -60):  # due 5 min ago, 3 h ago, and in an hour (not yet)
        made = await client.post(
            f"/api/v1/leads/{lead_id}/tasks",
            json={"type": "call_back", "due_at": (now - timedelta(minutes=minutes)).isoformat()},
        )
        assert made.status_code in (200, 201), made.text
    tasks = [i for i in (await bell(client))["items"] if i["kind"] == "task"]
    assert [t["title"] for t in tasks] == ["Task due now", "Task overdue"]
    assert tasks[0]["body"].startswith("Call back")


async def test_unassigned_only_for_people_who_see_that_list(client, make_user):
    agent, manager = await make_user("agent"), await make_user("sales_manager")
    await sign_in(client, await make_user("administrator"))
    _, key = await website_campaign(client, [])  # nobody in the round-robin
    await send_lead(client, key, phone())

    await sign_in(client, manager)
    waiting = [i for i in (await bell(client))["items"] if i["kind"] == "unassigned"]
    assert waiting and waiting[0]["title"] == "Lead waiting in Unassigned"
    await sign_in(client, agent)
    assert all(i["kind"] != "unassigned" for i in (await bell(client))["items"])


async def test_taking_a_lead_yourself_is_not_a_notification(client, make_user):
    admin = await make_user("administrator")
    await sign_in(client, admin)
    _, key = await website_campaign(client, [])
    await send_lead(client, key, phone())
    lead = next(i for i in (await bell(client))["items"] if i["kind"] == "unassigned")
    taken = await client.patch(
        f"/api/v1/leads/{lead['lead_id']}/owner", json={"owner_user_id": str(admin.id)}
    )
    assert taken.status_code == 200, taken.text
    assert all(i["kind"] != "assigned" for i in (await bell(client))["items"])
