"""Business Formation phase 2: renewal / CT / VAT reminders, Mark done, Liquidate, daily job."""

import random
from datetime import date, timedelta

import pytest

from app.core.config import get_settings
from app.core.dates import add_months

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"
CRON = "test-cron-secret"


async def sign_in(client, user):
    client.cookies.clear()
    response = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def day(offset: int) -> str:
    return str(date.today() + timedelta(days=offset))


async def client_lead(client) -> dict:
    lead = (
        await client.post(
            "/api/v1/leads",
            json={"first_name": "Bilal", "phone": f"+44770{random.randint(1_000_000, 9_999_999)}"},
        )
    ).json()
    programs = (await client.get("/api/v1/settings/programs")).json()
    uk = next(p for p in programs if p["name"] == "Business Formation")
    await client.patch(f"/api/v1/leads/{lead['id']}", json={"program_id": uk["id"]})
    return lead


async def add_company(client, lead, **dates) -> dict:
    body = {
        "company_name": f"Bilal Ventures {random.randint(1, 10**6)}",
        "country": "AE",
        "city": "Dubai",
        "jurisdiction_type": "freezone",
        "jurisdiction_name": "DMCC",
        "registration_date": day(-400),
        "renewal_date": day(200),
        "ct_registered_by_teg": True,
        "vat_registered_by_teg": True,
        **dates,
    }
    made = await client.post(f"/api/v1/leads/{lead['id']}/business-entities", json=body)
    assert made.status_code == 201, made.text
    return made.json()


async def reminders(client) -> list[dict]:
    response = await client.get("/api/v1/me/reminders")
    assert response.status_code == 200, response.text
    return response.json()


async def test_cycles_follow_the_dates_and_nothing_fires_early(client, make_user):
    await sign_in(client, await make_user("agent"))
    lead = await client_lead(client)
    company = await add_company(
        client, lead, renewal_date=day(200), ct_filing_date=day(150), vat_first_filing_date=day(45)
    )
    cycles = {c["obligation"]: c["due_date"] for c in company["open_cycles"]}
    assert cycles == {"renewal": day(200), "ct_filing": day(150), "vat_filing": day(45)}
    assert company["can_act"] is True
    assert await reminders(client) == []  # first phases are weeks away

    # Editing a date reschedules that obligation only.
    moved = await client.patch(
        f"/api/v1/business-entities/{company['id']}", json={"ct_filing_date": day(160)}
    )
    cycles = {c["obligation"]: c["due_date"] for c in moved.json()["open_cycles"]}
    assert cycles["ct_filing"] == day(160) and cycles["renewal"] == day(200)
    cleared = await client.patch(
        f"/api/v1/business-entities/{company['id']}", json={"ct_filing_date": None}
    )
    assert {c["obligation"] for c in cleared.json()["open_cycles"]} == {"renewal", "vat_filing"}


async def test_late_entry_fires_once_then_mark_done_moves_a_year(client, make_user):
    await sign_in(client, await make_user("agent"))
    lead = await client_lead(client)
    company = await add_company(client, lead, renewal_date=day(20))

    [reminder] = await reminders(client)  # 2 months and 1 month are past: only 1 month fires
    assert reminder["obligation"] == "renewal" and reminder["phase"] == "1_month"
    assert reminder["company_name"] == company["company_name"] and reminder["can_act"] is True
    assert reminder["done_label"] == "Renewed" and reminder["days_left"] == 20

    tasks = (await client.get("/api/v1/tasks", params={"view": "upcoming", "mine": True})).json()
    renewal_tasks = [t for t in tasks["items"] if t["type"] == "renewal"]
    assert len(renewal_tasks) == 1
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    assert any(i["kind"] == "compliance" and "Licence renewal" in i["title"] for i in bell)
    assert not any(i["kind"] == "task" for i in bell)  # no second "task due" alert

    done = await client.post(f"/api/v1/compliance-events/{reminder['cycle_id']}/done", json={})
    assert done.status_code == 200, done.text
    assert done.json()["renewal_date"] == str(add_months(date.today() + timedelta(days=20), 12))
    assert [c["obligation"] for c in done.json()["open_cycles"]] == ["renewal"]
    assert await reminders(client) == []
    again = await client.post(f"/api/v1/compliance-events/{reminder['cycle_id']}/done", json={})
    assert again.status_code == 422
    timeline = (await client.get(f"/api/v1/leads/{lead['id']}/activities")).json()
    assert any(
        a["type"] == "compliance_done" and a["meta"]["outcome"] == "renewed" for a in timeline
    )


async def test_vat_quarterly_close_snooze_and_done_from_my_tasks(client, make_user):
    await sign_in(client, await make_user("agent"))
    lead = await client_lead(client)
    await add_company(client, lead, vat_first_filing_date=day(10))
    [reminder] = await reminders(client)
    # Due in 10 days: "1 month" and "15 days" are both past; only the latest (15 days) fires.
    assert reminder["obligation"] == "vat_filing" and reminder["phase"] == "15_days"
    assert reminder["done_label"] == "Filed"

    snoozed = await client.post(f"/api/v1/me/reminders/{reminder['id']}/snooze", json={})
    assert snoozed.status_code == 204 and await reminders(client) == []

    tasks = (await client.get("/api/v1/tasks", params={"view": "upcoming", "mine": True})).json()
    [vat_task] = [t for t in tasks["items"] if t["type"] == "vat_filing"]
    completed = await client.patch(f"/api/v1/tasks/{vat_task['id']}", json={"completed": True})
    assert completed.status_code == 200, completed.text
    companies = (await client.get(f"/api/v1/leads/{lead['id']}/business-entities")).json()
    [vat] = [c for c in companies[0]["open_cycles"] if c["obligation"] == "vat_filing"]
    assert vat["due_date"] == str(add_months(date.today() + timedelta(days=10), 3))


async def test_closing_a_popup_only_acknowledges_that_phase(client, make_user):
    await sign_in(client, await make_user("agent"))
    lead = await client_lead(client)
    await add_company(client, lead, renewal_date=day(40))
    [reminder] = await reminders(client)
    assert reminder["phase"] == "2_months"  # 1 month before is still 10 days away
    closed = await client.post(f"/api/v1/me/reminders/{reminder['id']}/acknowledge", json={})
    assert closed.status_code == 204 and await reminders(client) == []
    companies = (await client.get(f"/api/v1/leads/{lead['id']}/business-entities")).json()
    assert companies[0]["open_cycles"][0]["obligation"] == "renewal"  # still open


async def test_liquidation_ends_everything(client, make_user):
    await sign_in(client, await make_user("agent"))
    lead = await client_lead(client)
    company = await add_company(
        client, lead, renewal_date=day(20), ct_filing_date=day(30), vat_first_filing_date=day(12)
    )
    assert len(await reminders(client)) == 3
    gone = await client.post(f"/api/v1/business-entities/{company['id']}/liquidate", json={})
    assert gone.status_code == 200, gone.text
    assert gone.json()["status"] == "liquidated" and gone.json()["open_cycles"] == []
    assert await reminders(client) == []
    tasks = (await client.get("/api/v1/tasks", params={"view": "upcoming", "mine": True})).json()
    assert not [t for t in tasks["items"] if t["type"] in ("renewal", "ct_filing", "vat_filing")]
    twice = await client.post(f"/api/v1/business-entities/{company['id']}/liquidate", json={})
    assert twice.status_code == 422


async def test_only_owner_manager_or_super_admin_can_act(client, make_user):
    manager = await make_user("head_of_sales")
    owner = await make_user("agent", reports_to=manager)
    await sign_in(client, owner)
    lead = await client_lead(client)
    await add_company(client, lead, renewal_date=day(20))
    [reminder] = await reminders(client)

    await sign_in(client, await make_user("administrator"))  # sees the lead, not in the chain
    refused = await client.post(f"/api/v1/compliance-events/{reminder['cycle_id']}/done", json={})
    assert refused.status_code == 403
    assert await reminders(client) == []  # pop-ups go to the owner only

    await sign_in(client, manager)
    done = await client.post(f"/api/v1/compliance-events/{reminder['cycle_id']}/done", json={})
    assert done.status_code == 200, done.text


async def test_daily_job_releases_due_phases_once(client, make_user):
    config = get_settings()
    saved, config.cron_secret = config.cron_secret, CRON
    try:
        await sign_in(client, await make_user("agent"))
        lead = await client_lead(client)
        await add_company(client, lead, renewal_date=day(20))
        assert (await client.get("/api/v1/jobs/compliance-reminders")).status_code == 401
        bearer = {"Authorization": f"Bearer {CRON}"}
        first = await client.get("/api/v1/jobs/compliance-reminders", headers=bearer)
        assert first.status_code == 200, first.text
        second = await client.get("/api/v1/jobs/compliance-reminders", headers=bearer)
        assert second.json()["results"] == {"teg": 0}  # idempotent: nothing released twice
        assert len(await reminders(client)) == 1
    finally:
        config.cron_secret = saved


# --- Phase 3: overdue, escalation, Skip, Reopen --------------------------------------------


async def as_of_yesterday(db_session_factory) -> None:
    """Pretend today's overdue pop-ups were shown yesterday (so the daily run shows them again)."""
    from sqlalchemy import text

    async with db_session_factory() as session:
        await session.execute(
            text(
                "UPDATE compliance_reminders SET released_at = released_at - interval '1 day' "
                "WHERE phase IN ('overdue', 'escalated')"
            )
        )
        await session.commit()


async def run_job(client):
    config = get_settings()
    saved, config.cron_secret = config.cron_secret, CRON
    try:
        response = await client.get(
            "/api/v1/jobs/compliance-reminders", headers={"Authorization": f"Bearer {CRON}"}
        )
        assert response.status_code == 200, response.text
    finally:
        config.cron_secret = saved


async def test_overdue_escalates_to_the_manager_and_repeats_daily(
    client, make_user, db_session_factory
):
    manager = await make_user("head_of_sales")
    owner = await make_user("agent", reports_to=manager)
    await sign_in(client, owner)
    lead = await client_lead(client)
    await add_company(client, lead, renewal_date=day(-3))  # entered late, already overdue

    [mine] = await reminders(client)
    assert mine["phase"] == "overdue" and mine["days_left"] == -3 and not mine["escalated"]
    assert mine["can_skip"] is False  # owners can't skip
    await client.post(f"/api/v1/me/reminders/{mine['id']}/acknowledge", json={})
    assert await reminders(client) == []

    await sign_in(client, manager)
    [theirs] = await reminders(client)  # the owner closing theirs doesn't close the manager's
    assert (
        theirs["escalated"]
        and theirs["can_skip"]
        and theirs["lead"]["owner"]["id"] == str(owner.id)
    )
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    assert any(i["title"].startswith("Escalated: Licence renewal overdue") for i in bell)

    await as_of_yesterday(db_session_factory)  # next morning
    await run_job(client)
    await sign_in(client, owner)
    [again] = await reminders(client)
    assert again["phase"] == "overdue"  # shows every day until done


async def test_no_manager_escalates_to_super_admins(client, make_user):
    admin = await make_user("super_admin")
    owner = await make_user("agent")  # no Reports to
    await sign_in(client, owner)
    lead = await client_lead(client)
    await add_company(client, lead, renewal_date=day(-1))
    await sign_in(client, admin)
    escalated = [r for r in await reminders(client) if r["lead"]["id"] == lead["id"]]
    assert [r["phase"] for r in escalated] == ["escalated"]


async def test_skip_needs_manager_and_reason_then_schedules_next(client, make_user):
    manager = await make_user("head_of_sales")
    owner = await make_user("agent", reports_to=manager)
    await sign_in(client, owner)
    lead = await client_lead(client)
    company = await add_company(client, lead, renewal_date=day(-5))
    cycle = company["open_cycles"][0]
    refused = await client.post(
        f"/api/v1/compliance-events/{cycle['id']}/skip", json={"reason": "not needed"}
    )
    assert refused.status_code == 403

    await sign_in(client, manager)
    no_reason = await client.post(
        f"/api/v1/compliance-events/{cycle['id']}/skip", json={"reason": ""}
    )
    assert no_reason.status_code == 422
    skipped = await client.post(
        f"/api/v1/compliance-events/{cycle['id']}/skip",
        json={"reason": "Client renewed with another agent"},
    )
    assert skipped.status_code == 200, skipped.text
    body = skipped.json()
    assert body["renewal_date"] == str(add_months(date.today() - timedelta(days=5), 12))
    assert body["recent_cycles"][0]["status"] == "skipped"
    assert body["recent_cycles"][0]["skip_reason"] == "Client renewed with another agent"
    assert await reminders(client) == []
    timeline = (await client.get(f"/api/v1/leads/{lead['id']}/activities")).json()
    assert any(a["type"] == "compliance_skipped" for a in timeline)


async def test_super_admin_reopens_a_cycle_and_a_company(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    lead = await client_lead(client)
    company = await add_company(client, lead, renewal_date=day(20))
    cycle = company["open_cycles"][0]
    done = (await client.post(f"/api/v1/compliance-events/{cycle['id']}/done", json={})).json()
    assert done["renewal_date"] != day(20)

    reopened = await client.post(f"/api/v1/compliance-events/{cycle['id']}/reopen", json={})
    assert reopened.status_code == 200, reopened.text
    body = reopened.json()
    assert body["renewal_date"] == day(20)  # back to the reopened cycle's date
    assert [c["id"] for c in body["open_cycles"]] == [cycle["id"]]
    assert any(r["cycle_id"] == cycle["id"] for r in await reminders(client))

    gone = await client.post(f"/api/v1/business-entities/{company['id']}/liquidate", json={})
    assert gone.json()["status"] == "liquidated"
    back = await client.post(f"/api/v1/business-entities/{company['id']}/reopen", json={})
    assert back.status_code == 200, back.text
    assert back.json()["status"] == "active" and back.json()["open_cycles"]
    audit = (await client.get("/api/v1/audit-logs", params={"limit": 50})).json()["items"]
    assert {"reopen", "liquidate"} <= {
        a["action"] for a in audit if a["entity_type"] == "business_entity"
    }

    await sign_in(client, await make_user("head_of_sales"))
    refused = await client.post(f"/api/v1/business-entities/{company['id']}/reopen", json={})
    assert refused.status_code == 403


async def test_super_admin_owner_without_manager_gets_one_popup(client, make_user):
    await sign_in(client, await make_user("super_admin"))  # top of the tree: no Reports to
    lead = await client_lead(client)
    await add_company(client, lead, renewal_date=day(-2))
    mine = [r for r in await reminders(client) if r["lead"]["id"] == lead["id"]]
    assert [r["phase"] for r in mine] == ["overdue"]  # not also "escalated" to themselves
