"""Business Formation phase 1: programme flag, lead programme, company records, list."""

import random
from datetime import date, timedelta

import pytest

from app.core.dates import add_months, next_quarterly

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    client.cookies.clear()
    response = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


async def uk_formation(client) -> dict:
    programs = (await client.get("/api/v1/settings/programs")).json()
    return next(p for p in programs if p["name"] == "Business Formation")


async def lead_for(client, **extra) -> dict:
    made = await client.post(
        "/api/v1/leads",
        json={"first_name": "Hamza", "last_name": "Iqbal",
              "phone": f"+44770{random.randint(1_000_000, 9_999_999)}",
              "email": f"hamza{random.randint(1, 10**6)}@example.com", **extra},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    return made.json()


COMPANY = {
    "company_name": "Iqbal Trading Ltd",
    "country": "GB",
    "city": "London",
    "jurisdiction_type": "mainland",
    "jurisdiction_name": "Companies House",
    "registration_date": "2026-03-15",
    "ct_registered_by_teg": True,
    "vat_registered_by_teg": False,
}


def test_month_arithmetic_holds_to_the_month_end():
    assert add_months(date(2026, 4, 30), -2) == date(2026, 2, 28)
    assert add_months(date(2028, 2, 29), 12) == date(2029, 2, 28)
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert next_quarterly(date(2026, 1, 28), date(2026, 5, 1)) == date(2026, 7, 28)
    assert next_quarterly(date(2026, 1, 28), date(2026, 1, 28)) == date(2026, 1, 28)


async def test_programme_flag_and_lead_programme(client, make_user):
    await sign_in(client, await make_user("administrator"))
    uk = await uk_formation(client)
    assert uk["is_business_formation"] is True  # flagged by the migration
    lead = await lead_for(client)
    assert lead["program"] is None

    refused = await client.post(f"/api/v1/leads/{lead['id']}/business-entities", json=COMPANY)
    assert refused.status_code == 422 and refused.json()["code"] == "not_business_formation"

    set_ = await client.patch(f"/api/v1/leads/{lead['id']}", json={"program_id": uk["id"]})
    assert set_.status_code == 200, set_.text
    assert set_.json()["program"] == {
        "id": uk["id"], "name": "Business Formation", "is_business_formation": True,
    }  # fmt: skip
    timeline = (await client.get(f"/api/v1/leads/{lead['id']}/activities")).json()
    edit = next(a for a in timeline if a["type"] == "edit")
    assert edit["meta"]["changes"]["programme"] == [None, "Business Formation"]

    other = await client.post(
        "/api/v1/settings/programs",
        json={"code": f"BF_{random.randint(100, 999)}", "name": "UAE Company Setup",
              "is_business_formation": True},
    )  # fmt: skip
    assert other.status_code == 201 and other.json()["is_business_formation"] is True


async def test_company_records_defaults_rules_and_list(client, make_user):
    await sign_in(client, await make_user("administrator"))
    uk = await uk_formation(client)
    lead = await lead_for(client)
    await client.patch(f"/api/v1/leads/{lead['id']}", json={"program_id": uk["id"]})

    made = await client.post(f"/api/v1/leads/{lead['id']}/business-entities", json=COMPANY)
    assert made.status_code == 201, made.text
    company = made.json()
    assert company["client_name"] == "Hamza Iqbal"  # pre-filled from the lead
    assert company["phone"] == lead["phone"] and company["email"] == lead["email"]
    assert company["renewal_date"] == "2027-03-15"  # registration + 1 year
    assert company["status"] == "active" and company["lead"]["id"] == lead["id"]

    today = date.today()
    second = await client.post(
        f"/api/v1/leads/{lead['id']}/business-entities",
        json={**COMPANY, "company_name": "Iqbal Holdings", "jurisdiction_type": "freezone",
              "jurisdiction_name": "DMCC", "country": "AE", "city": "Dubai",
              "registration_date": str(today - timedelta(days=400)),
              "renewal_date": str(today - timedelta(days=35)),
              "vat_first_filing_date": str(today - timedelta(days=20))},
    )  # fmt: skip
    assert second.status_code == 201, second.text
    held = second.json()
    assert held["next_due"]["obligation"] == "renewal" and held["next_due"]["days_left"] == -35
    assert held["next_vat_date"] == str(next_quarterly(today - timedelta(days=20), today))

    on_lead = (await client.get(f"/api/v1/leads/{lead['id']}/business-entities")).json()
    assert {c["company_name"] for c in on_lead} == {"Iqbal Trading Ltd", "Iqbal Holdings"}
    overdue = (await client.get("/api/v1/business-entities", params={"due": "overdue"})).json()
    assert held["id"] in {c["id"] for c in overdue["items"]}
    assert company["id"] not in {c["id"] for c in overdue["items"]}
    found = (await client.get("/api/v1/business-entities", params={"search": "DMCC"})).json()
    assert [c["id"] for c in found["items"] if c["lead"]["id"] == lead["id"]] == [held["id"]]

    bad = await client.patch(
        f"/api/v1/business-entities/{company['id']}", json={"renewal_date": "2026-01-01"}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "renewal_before_registration"
    moved = await client.patch(
        f"/api/v1/business-entities/{company['id']}",
        json={"ct_filing_date": "2027-06-30", "phone": "+971 50 123 4567"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["ct_filing_date"] == "2027-06-30"
    assert moved.json()["phone"] == "+971501234567"
    assert (await client.delete(f"/api/v1/business-entities/{held['id']}")).status_code == 204
    assert (await client.get(f"/api/v1/business-entities/{held['id']}")).status_code == 404


async def test_agents_see_only_their_clients_companies(client, make_user):
    owner, other = await make_user("agent"), await make_user("agent")
    await sign_in(client, owner)
    menus = (await client.get("/api/v1/auth/me")).json()["menus"]
    assert any(m["key"] == "business_formation" for m in menus)
    uk = await uk_formation(client)
    lead = await lead_for(client)
    await client.patch(f"/api/v1/leads/{lead['id']}", json={"program_id": uk["id"]})
    made = await client.post(f"/api/v1/leads/{lead['id']}/business-entities", json=COMPANY)
    assert made.status_code == 201, made.text
    company_id = made.json()["id"]
    assert (await client.delete(f"/api/v1/business-entities/{company_id}")).status_code == 403

    await sign_in(client, other)
    assert (await client.get(f"/api/v1/business-entities/{company_id}")).status_code == 404
    mine = (await client.get("/api/v1/business-entities")).json()
    assert company_id not in {c["id"] for c in mine["items"]}


async def test_add_company_from_the_list_for_new_or_existing_clients(client, make_user):
    await sign_in(client, await make_user("agent"))
    formation = await uk_formation(client)
    assert formation["code"] == "BUSINESS_FORMATION" and formation["country"] is None

    tag = random.randint(1, 10**6)
    new = await client.post(
        "/api/v1/business-entities",
        json={**COMPANY, "company_name": f"New Client Co {tag}",
              "new_client": {"first_name": "Zara", "last_name": f"Test{tag}",
                             "phone": f"+44771{random.randint(1_000_000, 9_999_999)}"}},
    )  # fmt: skip
    assert new.status_code == 201, new.text
    company = new.json()
    assert company["client_name"] == f"Zara Test{tag}" and company["phone"]
    lead = (await client.get(f"/api/v1/leads/{company['lead']['id']}")).json()
    assert lead["program"]["name"] == "Business Formation"

    existing = await lead_for(client)  # no programme yet
    added = await client.post(
        "/api/v1/business-entities", json={**COMPANY, "lead_id": existing["id"]}
    )
    assert added.status_code == 201, added.text
    switched = (await client.get(f"/api/v1/leads/{existing['id']}")).json()
    assert switched["program"]["id"] == formation["id"]

    both = await client.post(
        "/api/v1/business-entities",
        json={**COMPANY, "lead_id": existing["id"],
              "new_client": {"first_name": "X", "phone": "+447700900111"}},
    )  # fmt: skip
    assert both.status_code == 422

    ghost = f"Ghost{tag}"
    bad = await client.post(
        "/api/v1/business-entities",
        json={**COMPANY, "renewal_date": "2026-01-01",
              "new_client": {"first_name": ghost, "phone": "+447700900222"}},
    )  # fmt: skip
    assert bad.status_code == 422 and bad.json()["code"] == "renewal_before_registration"
    found = (await client.get("/api/v1/leads", params={"search": ghost})).json()
    assert found["total"] == 0  # nothing left behind
