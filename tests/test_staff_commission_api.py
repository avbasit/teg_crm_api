"""Staff commission: rates (standard and personal), commission earned, rights and scope."""

import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.staff_commission_service import commission_for, rate_at

PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text


async def close_deal(client, won: str, **fields) -> dict:
    made = await client.post(
        "/api/v1/leads",
        json={"first_name": "Client", "phone": f"+97150{random.randint(1_000_000, 9_999_999)}"},
    )
    assert made.status_code == 201, made.text
    lead = made.json()
    await client.post(
        f"/api/v1/leads/{lead['id']}/activities", json={"type": "call", "outcome": "answered"}
    )
    if fields:
        edit = await client.patch(f"/api/v1/leads/{lead['id']}", json=fields)
        assert edit.status_code == 200, edit.text
    done = await client.patch(f"/api/v1/leads/{lead['id']}/status", json={"status_id": won})
    assert done.status_code == 200, done.text
    return lead


async def set_rate(client, **body):
    return await client.put("/api/v1/staff-commission/rates", json=body)


@pytest.mark.anyio
@pytest.mark.live_db
async def test_rates_commission_rights_and_scope(client, make_user):
    agent = await make_user("agent")
    other = await make_user("agent")
    await sign_in(client, await make_user("super_admin"))
    page = (await client.get("/api/v1/staff-commission")).json()
    assert page["can_edit"] and page["scope"] == "all"
    visa, residency = (p["id"] for p in page["programmes"][:2])
    won = next(
        s["id"]
        for s in (await client.get("/api/v1/settings/lead-statuses")).json()
        if s["reference"] == "deal_closed"
    )

    assert (
        await set_rate(client, program_id=visa, rate_type="percent", rate_value=5)
    ).status_code == 204
    fixed = await set_rate(
        client, program_id=residency, rate_type="fixed", rate_value=300, currency="aed"
    )
    assert fixed.status_code == 204, fixed.text
    personal = await set_rate(
        client, program_id=visa, user_id=str(agent.id), rate_type="percent", rate_value=8
    )
    assert personal.status_code == 204
    bad = await set_rate(client, program_id=visa, rate_type="percent", rate_value=120)
    assert bad.status_code == 422
    no_currency = await set_rate(client, program_id=visa, rate_type="fixed", rate_value=10)
    assert no_currency.status_code == 422 and no_currency.json()["code"] == "invalid_currency"

    # The agent closes three deals: a percentage, a fixed amount, and one without a programme.
    await sign_in(client, agent)
    await close_deal(client, won, program_id=visa, deal_value=10000)
    await close_deal(client, won, program_id=residency)
    await close_deal(client, won)
    mine = (await client.get("/api/v1/staff-commission")).json()
    assert not mine["can_edit"] and mine["scope"] == "own"
    assert [s["id"] for s in mine["staff"]] == [str(agent.id)]
    by_issue = {d["issue"]: d for d in mine["deals"]}
    assert len(mine["deals"]) == 3
    percent = next(
        d for d in mine["deals"] if d["programme"] and d["rate"]["rate_type"] == "percent"
    )
    assert percent["rate"]["personal"] and Decimal(percent["commission"]["amount"]) == 800
    assert percent["commission"]["currency"] == "USD"
    flat = next(d for d in mine["deals"] if d["rate"] and d["rate"]["rate_type"] == "fixed")
    assert flat["commission"] == {"currency": "AED", "amount": "300.00"} and flat["issue"] is None
    assert by_issue["no_programme"]["commission"] is None
    [total] = mine["totals"]
    assert total["deals"] == 3 and total["to_check"] == 1
    assert {a["currency"]: Decimal(a["amount"]) for a in total["amounts"]} == {
        "AED": 300,
        "USD": 800,
    }
    assert {(r["program_id"], r["user_id"]) for r in mine["rates"]} == {
        (visa, None),
        (residency, None),
        (visa, str(agent.id)),
    }
    assert (await set_rate(client, program_id=visa, rate_type="none")).status_code == 403
    tomorrow = (date.today() + timedelta(days=2)).isoformat()
    later = await client.get(
        "/api/v1/staff-commission", params={"date_from": tomorrow, "date_to": tomorrow}
    )
    assert later.json()["deals"] == []

    # Another agent sees none of it, nor the first agent's own rate.
    await sign_in(client, other)
    theirs = (await client.get("/api/v1/staff-commission")).json()
    assert theirs["deals"] == [] and all(r["user_id"] is None for r in theirs["rates"])

    # Administrators see everyone but can't change rates.
    await sign_in(client, await make_user("administrator"))
    everyone = await client.get("/api/v1/staff-commission", params={"user_id": str(agent.id)})
    assert len(everyone.json()["deals"]) == 3
    assert (await set_rate(client, program_id=visa, rate_type="none")).status_code == 403

    # Clearing the personal rate: the old version stays in history, the standard rate shows.
    await sign_in(client, await make_user("super_admin"))
    cleared = await set_rate(client, program_id=visa, user_id=str(agent.id), rate_type=None)
    assert cleared.status_code == 204
    after = (await client.get("/api/v1/staff-commission")).json()
    assert all(r["user_id"] is None for r in after["rates"])


def _rate(start: datetime, end: datetime | None, value: int):
    return SimpleNamespace(
        created_at=start,
        ended_at=end,
        rate_type="percent",
        rate_value=Decimal(value),
        currency=None,
    )


def test_rate_in_force_on_the_closing_day():
    t = datetime(2026, 12, 1, tzinfo=UTC)
    first = _rate(t, t + timedelta(days=10), 5)
    second = _rate(t + timedelta(days=10), t + timedelta(days=20), 10)  # then cleared
    rows = [second, first]
    assert rate_at(rows, t - timedelta(days=30)) is first  # before rates were set
    assert rate_at(rows, t + timedelta(days=3)) is first
    assert rate_at(rows, t + timedelta(days=12)) is second
    assert rate_at(rows, t + timedelta(days=25)) is None  # cleared: no rate
    assert rate_at([], t) is None


def test_commission_amounts():
    pct = _rate(datetime.now(UTC), None, 7)
    assert commission_for(pct, Decimal("1234.50"), "USD").amount == Decimal("86.42")
    assert commission_for(pct, None, "USD") is None
    none = SimpleNamespace(rate_type="none", rate_value=Decimal(0), currency=None)
    assert commission_for(none, Decimal(100), "AED").amount == 0
