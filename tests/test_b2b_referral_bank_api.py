"""Partner referral codes and bank details (migration 0023)."""

import random
import uuid

import pytest
from test_b2b_tracking_api import as_partner, as_staff, fakes, register, world  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

VALID_IBAN = "AE070331234567890123456"
BANK = {
    "account_name": "Tracker Consultants LLC",
    "bank_name": "Emirates NBD",
    "bank_country": "United Arab Emirates",
    "currency": "aed",
    "iban": "ae07 0331 2345 6789 0123 456",
    "swift": "EBILAEAD",
}


async def give_code(client, make_user, partner, code):
    await as_staff(client, await make_user("super_admin"))
    r = await client.put(f"/api/v1/b2b/partners/{partner['id']}/referral-code", json={"code": code})
    assert r.status_code == 200, r.text
    assert r.json()["referral_code"] == code.upper()


async def teg_lead(db_session_factory, programme_id: str, owner=None) -> tuple[str, str]:
    """A lead TEG got directly (website), owned by ``owner``."""
    from sqlalchemy import select

    from app.models import Lead, LeadStatus, Organization

    phone = f"+97155{random.randint(1_000_000, 9_999_999)}"
    async with db_session_factory() as session:
        org = await session.scalar(select(Organization).where(Organization.slug == "teg"))
        status = await session.scalar(
            select(LeadStatus).where(
                LeadStatus.organization_id == org.id, LeadStatus.reference == "not_contacted"
            )
        )
        lead = Lead(
            organization_id=org.id,
            owner_user_id=owner.id if owner else None,
            program_id=uuid.UUID(programme_id),
            status_id=status.id,
            first_name="Direct",
            last_name="Client",
            phone_raw=phone,
            phone_e164=phone,
            source="webhook",
            times_assigned=1 if owner else 0,
        )
        session.add(lead)
        await session.commit()
        return str(lead.id), phone


async def test_codes_are_generated_from_the_name(db_session_factory):
    from sqlalchemy import select

    from app.models import Organization, Partner
    from app.services import referral_service

    async with db_session_factory() as session:
        org = await session.scalar(select(Organization).where(Organization.slug == "teg"))
        codes = []
        for name in ("São Tomé Advisors", "Sao Partners", "123 Ltd", None):
            partner = Partner(
                organization_id=org.id, code=f"P-R{uuid.uuid4().hex[:5]}", legal_name=name
            )
            session.add(partner)
            await session.flush()
            codes.append(await referral_service.ensure_code(session, partner))
        assert codes[:2] == ["SAO01", "SAO02"]
        assert codes[2] == "LTD01" and codes[3] == "XXX01"
        assert await referral_service.ensure_code(session, partner) == "XXX01"  # kept
        await session.rollback()


async def test_staff_apply_a_referral_code(client, world, make_user, fakes, db_session_factory):  # noqa: F811
    _drive, email = fakes
    partner = await world["make_partner"]()
    await give_code(client, make_user, partner, "zet01")
    agent = await make_user("agent")
    lead_id, _ = await teg_lead(db_session_factory, world["programmes"][0], owner=agent)

    await as_staff(client, agent)
    found = (await client.get("/api/v1/referral-codes/zet-01")).json()
    assert found["partner_id"] == partner["id"]
    assert [p["id"] for p in found["programmes"]] == [world["programmes"][0]]
    assert (await client.get("/api/v1/referral-codes/NOPE99")).status_code == 404

    unknown = await client.post(f"/api/v1/leads/{lead_id}/referral-code", json={"code": "NOPE99"})
    assert unknown.status_code == 422 and unknown.json()["code"] == "unknown_code"
    wrong = await client.post(
        f"/api/v1/leads/{lead_id}/referral-code",
        json={"code": "ZET01", "program_id": world["programmes"][1]},
    )
    assert wrong.status_code == 422 and wrong.json()["code"] == "programme_not_in_agreement"

    done = await client.post(f"/api/v1/leads/{lead_id}/referral-code", json={"code": "ZET01"})
    assert done.status_code == 200, done.text
    assert done.json()["outcome"] == "credited"
    assert email.sent[-1].to == partner["email"]
    assert "ZET01" in email.sent[-1].text

    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    lead = (await client.get(f"/api/v1/leads/{lead_id}")).json()
    assert lead["partner"]["partner_id"] == partner["id"]
    assert lead["referral_code"] == "ZET01"
    assert lead["owner"] is None  # the agent can't work partner clients
    again = await client.post(f"/api/v1/leads/{lead_id}/referral-code", json={"code": "ZET01"})
    assert again.status_code == 409

    await as_partner(client, partner)
    clients = (await client.get("/api/v1/partner/clients")).json()
    assert [c["client_name"] for c in clients] == ["Direct Client"]
    assert clients[0]["status"] == "registered"


async def test_code_for_a_client_held_by_another_partner_is_a_claim(
    client,
    world,  # noqa: F811
    make_user,
    fakes,  # noqa: F811
    db_session_factory,
):
    holder = await world["make_partner"]()
    claimant = await world["make_partner"]()
    await give_code(client, make_user, claimant, "CLM01")
    await as_partner(client, holder)
    reg = await register(client, world["programmes"][0])
    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    held = (await client.get("/api/v1/b2b/clients", params={"partner_id": holder["id"]})).json()
    lead_id = held["items"][0]["lead_id"]
    assert reg

    r = await client.post(f"/api/v1/leads/{lead_id}/referral-code", json={"code": "CLM01"})
    assert r.status_code == 200 and r.json()["outcome"] == "claim"
    claims = (await client.get("/api/v1/b2b/duplicates", params={"state": "pending"})).json()
    assert any(
        c["claimant_id"] == claimant["id"]
        and c["matched_lead_id"] == lead_id
        and "referral code" in c["match_keys"]
        for c in claims
    )
    lead = (await client.get(f"/api/v1/leads/{lead_id}")).json()
    assert lead["partner"]["partner_id"] == holder["id"]  # the first holder keeps it


async def test_referral_code_on_a_website_form(client, world, make_user, fakes):  # noqa: F811
    partner = await world["make_partner"]()
    await give_code(client, make_user, partner, "WEB01")
    agent = await make_user("agent")
    created = await client.post(
        "/api/v1/campaigns",
        json={
            "name": f"Referral test {random.randint(1, 10**6)}",
            "campaign_type": "website",
            "program_id": world["programmes"][0],
            "agents": [{"user_id": str(agent.id)}],
        },
    )
    assert created.status_code == 201, created.text
    campaign = created.json()
    key = (
        await client.post(f"/api/v1/campaigns/{campaign['id']}/api-keys", json={"name": "Web"})
    ).json()["key"]
    client.cookies.clear()
    for code in ("web01", "BAD77"):
        r = await client.post(
            "/api/v1/intake/leads",
            json={
                "name": f"Form {code}",
                "phone": f"+97156{random.randint(1_000_000, 9_999_999)}",
                "referral_code": code,
            },
            headers={"X-Api-Key": key},
        )
        assert r.status_code in (200, 201), r.text

    await as_staff(client, await make_user("super_admin"))
    leads = (
        await client.get("/api/v1/leads", params={"campaign_id": campaign["id"], "limit": 10})
    ).json()["items"]
    by_name = {lead["full_name"]: lead for lead in leads}
    credited = (await client.get(f"/api/v1/leads/{by_name['Form web01']['id']}")).json()
    assert credited["partner"]["partner_id"] == partner["id"] and credited["owner"] is None
    plain = (await client.get(f"/api/v1/leads/{by_name['Form BAD77']['id']}")).json()
    assert plain["partner"] is None and plain["owner"]["id"] == str(agent.id)
    assert plain["referral_code"] == "BAD77"


async def test_bank_details(client, world, make_user, fakes):  # noqa: F811
    _drive, email = fakes
    partner = await world["make_partner"]()
    await as_partner(client, partner)
    bad = await client.put("/api/v1/partner/bank-details", json={**BANK, "iban": "AE070331234"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_iban"
    ok = await client.put("/api/v1/partner/bank-details", json=BANK)
    assert ok.status_code == 200, ok.text
    saved = ok.json()["bank_details"]
    assert saved["iban"] == VALID_IBAN and saved["currency"] == "AED" and not saved["masked"]
    locked = await client.put("/api/v1/partner/bank-details", json=BANK)
    assert locked.status_code == 409 and locked.json()["code"] == "bank_locked"

    await as_staff(client, await make_user("partnerships_manager"))
    seen = (await client.get(f"/api/v1/b2b/partners/{partner['id']}")).json()["bank_details"]
    assert seen["masked"] and seen["iban"].endswith("3456") and "0331" not in seen["iban"]
    denied = await client.put(f"/api/v1/b2b/partners/{partner['id']}/bank-details", json=BANK)
    assert denied.status_code == 403

    await as_staff(client, await make_user("administrator"))
    full = (await client.get(f"/api/v1/b2b/partners/{partner['id']}")).json()["bank_details"]
    assert full["iban"] == VALID_IBAN and not full["masked"]

    await as_staff(client, await make_user("super_admin"))
    changed = await client.put(
        f"/api/v1/b2b/partners/{partner['id']}/bank-details",
        json={**BANK, "iban": None, "account_number": "1234 5678 90", "bank_name": "Mashreq"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["bank_details"]["account_number"] == "1234567890"
    assert email.sent[-1].to == partner["email"]
    assert "ending 7890" in email.sent[-1].text
