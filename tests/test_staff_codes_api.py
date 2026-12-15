"""Staff codes (S + location letter + shared number) and staff locations."""

import re
import uuid

import pytest
from sqlalchemy import text

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]
PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def add_user(client, location_id=None, role="agent") -> dict:
    roles = (await client.get("/api/v1/roles")).json()
    body = {
        "username": f"staff.{uuid.uuid4().hex[:8]}",
        "full_name": "New Staff",
        "role_id": next(r["id"] for r in roles if r["key"] == role),
        "temporary_password": "Temporary-Pass-1",
    }
    if location_id:
        body["staff_location_id"] = location_id
    made = await client.post("/api/v1/users", json=body)
    assert made.status_code == 201, made.text
    return made.json()


def number(code: str) -> int:
    match = re.fullmatch(r"S[A-Z](\d+)", code)
    assert match, code
    return int(match.group(1))


async def test_codes_are_given_on_creation_and_never_change(client, make_user, db_session_factory):
    admin = await make_user("administrator")
    me = await sign_in(client, admin)
    assert number(me["user"]["staff_code"]) >= 1001

    offices = (await client.get("/api/v1/settings/staff-locations")).json()
    head = offices[0]  # first in the list, so new staff without a location go here
    assert head["name"] == "Head Office" and head["letter"] == "D" and head["is_active"]
    assert {o["letter"] for o in offices} >= {"D", "M", "U"}  # Mississauga, UK (0028)

    # No location chosen: the first active location's letter.
    first = await add_user(client)
    assert first["staff_code"].startswith("SD") and first["staff_location"]["id"] == head["id"]

    # A second location: its letter, and the number series is shared.
    lahore = await client.post(
        "/api/v1/settings/staff-locations", json={"name": "Lahore", "letter": "l"}
    )
    assert lahore.status_code == 201, lahore.text
    lahore = lahore.json()
    assert lahore["letter"] == "L"
    second = await add_user(client, lahore["id"])
    assert second["staff_code"].startswith("SL")
    assert number(second["staff_code"]) == number(first["staff_code"]) + 1

    taken = await client.post(
        "/api/v1/settings/staff-locations", json={"name": "Lisbon", "letter": "L"}
    )
    assert taken.status_code == 409

    # Moving location, or changing a location's letter, keeps existing codes.
    moved = await client.patch(
        f"/api/v1/users/{first['id']}", json={"staff_location_id": lahore["id"]}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["staff_code"] == first["staff_code"]
    assert moved.json()["staff_location"]["name"] == "Lahore"
    relettered = await client.patch(
        f"/api/v1/settings/staff-locations/{lahore['id']}", json={"letter": "Q"}
    )
    assert relettered.status_code == 200 and relettered.json()["letter"] == "Q"
    again = (await client.get(f"/api/v1/users/{second['id']}")).json()
    assert again["staff_code"] == second["staff_code"]
    third = await add_user(client, lahore["id"])
    assert third["staff_code"].startswith("SQ")

    # A switched-off location can't be chosen; staff counts are shown.
    await client.patch(
        f"/api/v1/settings/staff-locations/{lahore['id']}", json={"is_active": False}
    )
    roles = (await client.get("/api/v1/roles")).json()
    off = await client.post(
        "/api/v1/users",
        json={
            "username": f"staff.{uuid.uuid4().hex[:8]}",
            "full_name": "Nope",
            "role_id": next(r["id"] for r in roles if r["key"] == "agent"),
            "temporary_password": "Temporary-Pass-1",
            "staff_location_id": lahore["id"],
        },
    )
    assert off.status_code == 422 and off.json()["code"] == "location_inactive"
    listed = {
        loc["name"]: loc for loc in (await client.get("/api/v1/settings/staff-locations")).json()
    }
    assert listed["Lahore"]["staff_count"] == 3

    # Find staff by code.
    found = (await client.get("/api/v1/users", params={"search": second["staff_code"]})).json()
    assert [u["id"] for u in found["items"]] == [second["id"]]

    # The database itself refuses to change a code.
    async with db_session_factory() as session:
        with pytest.raises(Exception, match="never changes"):
            await session.execute(
                text("UPDATE users SET staff_code = 'SL1' WHERE id = :id"), {"id": second["id"]}
            )


async def test_only_customizers_manage_locations(client, make_user):
    await sign_in(client, await make_user("agent"))
    assert (await client.get("/api/v1/settings/staff-locations")).status_code == 200
    denied = await client.post(
        "/api/v1/settings/staff-locations", json={"name": "Karachi", "letter": "K"}
    )
    assert denied.status_code == 403
