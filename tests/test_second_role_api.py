"""A second role per user: rights of both roles combine (migration 0021).

Run against a database with ``RUN_DB_TESTS=1``; every test is rolled back (see conftest).
"""

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    response = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def role_ids(client):
    return {r["key"]: r["id"] for r in (await client.get("/api/v1/roles")).json()}


async def test_agent_who_is_also_partnerships_manager_gets_both_sets_of_rights(client, make_user):
    agent = await make_user("agent")
    body = await sign_in(client, agent)
    assert not body["permissions"].get("b2b.applications", {}).get("view")

    await client.post("/api/v1/auth/logout")
    await sign_in(client, await make_user("super_admin"))
    roles = await role_ids(client)
    saved = await client.patch(
        f"/api/v1/users/{agent.id}", json={"second_role_id": roles["partnerships_manager"]}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["role"]["key"] == "agent"
    assert saved.json()["second_role"]["key"] == "partnerships_manager"

    listed = await client.get("/api/v1/users", params={"role_id": roles["partnerships_manager"]})
    assert agent.username in {u["username"] for u in listed.json()["items"]}
    counts = {r["key"]: r["user_count"] for r in (await client.get("/api/v1/roles")).json()}
    assert counts["partnerships_manager"] >= 1

    await client.post("/api/v1/auth/logout")
    body = await sign_in(client, agent)
    assert body["user"]["second_role"]["key"] == "partnerships_manager"
    assert body["permissions"]["b2b.applications"]["view"] is True
    assert body["permissions"]["leads.all"]["view"] is True  # still an agent
    assert "b2b" in {m["key"] for m in body["menus"]}

    # Removing the second role takes the B2B rights away again.
    await client.post("/api/v1/auth/logout")
    await sign_in(client, await make_user("super_admin"))
    cleared = await client.patch(f"/api/v1/users/{agent.id}", json={"second_role_id": None})
    assert cleared.status_code == 200 and cleared.json()["second_role"] is None
    await client.post("/api/v1/auth/logout")
    body = await sign_in(client, agent)
    assert not body["permissions"].get("b2b.applications", {}).get("view")


async def test_second_role_rules(client, make_user):
    agent = await make_user("agent")
    await sign_in(client, await make_user("super_admin"))
    roles = await role_ids(client)

    same = await client.patch(f"/api/v1/users/{agent.id}", json={"second_role_id": roles["agent"]})
    assert same.status_code == 422 and same.json()["code"] == "second_role_same"

    boss = await client.patch(
        f"/api/v1/users/{agent.id}", json={"second_role_id": roles["super_admin"]}
    )
    assert boss.status_code == 422 and boss.json()["code"] == "second_role_super_admin"

    created = await client.post(
        "/api/v1/users",
        json={
            "username": "dual.role.x1",
            "full_name": "Dual Role",
            "role_id": roles["agent"],
            "second_role_id": roles["partnerships_manager"],
            "temporary_password": "Temporary-Pass-1",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["second_role"]["key"] == "partnerships_manager"

    # Promoting the user to their second role leaves them with that one role.
    promoted = await client.patch(
        f"/api/v1/users/{created.json()['id']}", json={"role_id": roles["partnerships_manager"]}
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["role"]["key"] == "partnerships_manager"
    assert promoted.json()["second_role"] is None


async def test_a_manager_must_outrank_both_roles(client, make_user):
    sales_manager = await make_user("sales_manager")  # level 50
    await sign_in(client, await make_user("super_admin"))
    roles = await role_ids(client)
    response = await client.post(
        "/api/v1/users",
        json={
            "username": "dual.role.x2",
            "full_name": "Dual Role Two",
            "role_id": roles["agent"],
            "second_role_id": roles["head_of_sales"],  # level 70
            "reports_to_user_id": str(sales_manager.id),
            "temporary_password": "Temporary-Pass-1",
        },
    )
    assert response.status_code == 422 and response.json()["code"] == "invalid_manager"
