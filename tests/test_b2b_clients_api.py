"""B2B phase B2: client registration, first-registration protection, claims, visibility."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"
PARTNER_PASSWORD = "Partner-Pass-2026"


@pytest.fixture
async def setup(db_session_factory):
    """Two programmes, and a factory for active partners (login, engagements, programmes)."""
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.models import (
        Organization,
        Partner,
        PartnerEngagement,
        PartnerEngagementProgram,
        PartnerUser,
        Program,
    )

    async with db_session_factory() as session:
        org = await session.scalar(select(Organization).where(Organization.slug == "teg"))
        programmes = [
            Program(
                organization_id=org.id,
                code=f"B2C{uuid.uuid4().hex[:6]}".upper(),
                name=f"Zeta Visa {i}",
                is_active=True,
            )
            for i in (1, 2)
        ]
        session.add_all(programmes)
        await session.commit()
        org_id, programme_ids = org.id, [p.id for p in programmes]

    async def make_partner(*, status="active", engagements=("b2b_collaborator",)):
        async with db_session_factory() as session:
            partner = Partner(
                organization_id=org_id,
                code=f"P-T{uuid.uuid4().hex[:5]}",
                partner_type="company",
                legal_name=f"Partner {uuid.uuid4().hex[:4]}",
                status=status,
                address={},
            )
            session.add(partner)
            await session.flush()
            email = f"p{uuid.uuid4().hex[:8]}@example.com"
            session.add(
                PartnerUser(
                    organization_id=org_id,
                    partner_id=partner.id,
                    email=email,
                    password_hash=hash_password(PARTNER_PASSWORD),
                    status="active",
                )
            )
            ids = {}
            for engagement_type in engagements:
                engagement = PartnerEngagement(
                    organization_id=org_id,
                    partner_id=partner.id,
                    engagement_type=engagement_type,
                    status="active",
                )
                session.add(engagement)
                await session.flush()
                session.add(
                    PartnerEngagementProgram(
                        engagement_id=engagement.id, program_id=programme_ids[0]
                    )
                )
                ids[engagement_type] = str(engagement.id)
            await session.commit()
            return {"id": str(partner.id), "email": email, "engagements": ids}

    return {"programmes": [str(p) for p in programme_ids], "make_partner": make_partner}


async def as_partner(client, partner):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/partner/auth/login", json={"email": partner["email"], "password": PARTNER_PASSWORD}
    )
    assert r.status_code == 200, r.text


async def as_staff(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text


def client_body(programme, **extra):
    unique = uuid.uuid4().hex[:6]
    return {
        "full_name": "Omar Haddad",
        "phone": f"+97150{int(unique, 16) % 10**7:07d}",
        "email": f"omar.{unique}@example.com",
        "nationality": "Jordanian",
        "residence_country": "United Arab Emirates",
        "program_id": programme,
        "consent": True,
        **extra,
    }


async def test_register_creates_a_partner_lead_only_b2b_roles_see(client, setup, make_user):
    partner = await setup["make_partner"]()
    await as_partner(client, partner)
    body = client_body(setup["programmes"][0], budget="USD 500k", notes="Wants to move in 2027")
    made = await client.post("/api/v1/partner/clients", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["status"] == "registered"
    again = await client.post("/api/v1/partner/clients", json=body)
    assert again.status_code == 409 and again.json()["code"] == "already_yours"
    assert [c["client_name"] for c in (await client.get("/api/v1/partner/clients")).json()] == [
        "Omar Haddad"
    ]

    # Checks on what the partner sent.
    no_consent = await client.post(
        "/api/v1/partner/clients", json={**client_body(setup["programmes"][0]), "consent": False}
    )
    assert no_consent.status_code == 422
    other_programme = await client.post(
        "/api/v1/partner/clients", json=client_body(setup["programmes"][1])
    )
    assert (
        other_programme.status_code == 422
        and other_programme.json()["code"] == "programme_not_in_agreement"
    )
    local_number = await client.post(
        "/api/v1/partner/clients", json=client_body(setup["programmes"][0], phone="050 123 4567")
    )
    assert local_number.status_code == 422 and local_number.json()["code"] == "phone_country_code"

    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    rows = (await client.get("/api/v1/b2b/clients", params={"partner_id": partner["id"]})).json()
    assert rows["total"] == 1
    row = rows["items"][0]
    assert row["owner"] is None and row["engagement_type"] == "b2b_collaborator"
    lead = (await client.get(f"/api/v1/leads/{row['lead_id']}")).json()
    assert lead["source"] == "partner" and lead["partner"]["code"].startswith("P-T")
    assert lead["form_answers"]["Nationality"] == "Jordanian" and lead["budget_text"] == "USD 500k"
    assert lead["program"]["id"] == setup["programmes"][0]

    for role in ("agent", "head_of_sales", "sales_manager"):
        await as_staff(client, await make_user(role))
        assert (await client.get(f"/api/v1/leads/{row['lead_id']}")).status_code == 404
        listed = (await client.get("/api/v1/leads", params={"search": body["email"]})).json()
        assert listed["total"] == 0, role
        assert (await client.get("/api/v1/b2b/clients")).status_code == 403

    admin = await make_user("administrator")
    agent = await make_user("agent")
    await as_staff(client, admin)
    assert (await client.get(f"/api/v1/leads/{row['lead_id']}")).status_code == 200
    refused = await client.patch(
        f"/api/v1/leads/{row['lead_id']}/owner", json={"owner_user_id": str(agent.id)}
    )
    assert refused.status_code == 422 and refused.json()["code"] == "not_b2b_user"
    given = await client.patch(
        f"/api/v1/leads/{row['lead_id']}/owner", json={"owner_user_id": str(pm.id)}
    )
    assert given.status_code == 200, given.text


async def test_second_partner_gets_a_claim_and_learns_nothing(client, setup, make_user):
    first = await setup["make_partner"]()
    second = await setup["make_partner"]()
    body = client_body(setup["programmes"][0])
    await as_partner(client, first)
    assert (await client.post("/api/v1/partner/clients", json=body)).json()[
        "status"
    ] == "registered"

    await as_partner(client, second)
    claim = await client.post(
        "/api/v1/partner/clients", json={**body, "full_name": "O. Haddad", "phone": "+447700900123"}
    )
    assert claim.status_code == 201
    shown = claim.json()
    assert shown["status"] == "already_registered"
    assert set(shown) == {
        "id",
        "client_name",
        "email",
        "phone",
        "programme",
        "engagement_type",
        "registered_at",
        "milestone",
        "status",
    }
    # Partner B never sees partner A's clients.
    assert [c["client_name"] for c in (await client.get("/api/v1/partner/clients")).json()] == [
        "O. Haddad"
    ]

    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    claims = [
        c
        for c in (await client.get("/api/v1/b2b/duplicates")).json()
        if c["claimant_id"] == second["id"]
    ]
    assert len(claims) == 1
    c = claims[0]
    assert c["outcome"] == "duplicate_partner" and c["match_keys"] == ["email"]
    assert c["holder_code"] and c["matched_name"] == "Omar Haddad" and c["resolution"] is None

    no_reason = await client.post(
        f"/api/v1/b2b/duplicates/{c['id']}/resolve", json={"action": "override"}
    )
    assert no_reason.status_code == 422
    done = await client.post(
        f"/api/v1/b2b/duplicates/{c['id']}/resolve",
        json={"action": "override", "reason": "Partner B introduced the client first by email"},
    )
    assert done.status_code == 204, done.text
    again = await client.post(
        f"/api/v1/b2b/duplicates/{c['id']}/resolve", json={"action": "confirm"}
    )
    assert again.status_code == 409
    lead = (await client.get(f"/api/v1/leads/{c['matched_lead_id']}")).json()
    assert lead["partner"]["partner_id"] == second["id"]
    resolved = [
        x
        for x in (await client.get("/api/v1/b2b/duplicates", params={"state": "resolved"})).json()
        if x["id"] == c["id"]
    ]
    assert resolved[0]["resolution"] == "overridden" and resolved[0]["resolved_by"]

    await as_partner(client, second)
    assert (await client.get("/api/v1/partner/clients")).json()[0]["status"] == "registered"
    await as_partner(client, first)
    assert (await client.get("/api/v1/partner/clients")).json()[0]["status"] == "already_registered"


async def test_teg_direct_leads_are_protected_until_inactive(
    client, setup, make_user, db_session_factory
):
    from app.models import Lead

    admin = await make_user("administrator")
    agent = await make_user("agent")
    await as_staff(client, admin)
    phone = f"+97155{uuid.uuid4().int % 10**7:07d}"
    direct = await client.post(
        "/api/v1/leads",
        json={
            "first_name": "Lina",
            "last_name": "Saab",
            "phone": phone,
            "owner_user_id": str(agent.id),
        },
    )
    assert direct.status_code == 201, direct.text
    direct_id = direct.json()["id"]

    partner = await setup["make_partner"]()
    await as_partner(client, partner)
    body = client_body(setup["programmes"][0], full_name="Lina Saab", phone=phone)
    assert (await client.post("/api/v1/partner/clients", json=body)).json()[
        "status"
    ] == "already_registered"

    await as_staff(client, admin)
    claim = next(
        c
        for c in (await client.get("/api/v1/b2b/duplicates")).json()
        if c["claimant_id"] == partner["id"]
    )
    assert (
        claim["outcome"] == "duplicate_direct"
        and claim["holder_code"] is None
        and claim["match_keys"] == ["phone"]
    )
    assert (
        await client.post(
            f"/api/v1/b2b/duplicates/{claim['id']}/resolve", json={"action": "confirm"}
        )
    ).status_code == 204

    # No activity on TEG's lead for 13 months: protection has lapsed and the partner can take over.
    async with db_session_factory() as session:
        lead = await session.get(Lead, uuid.UUID(direct_id))
        old = datetime.now(UTC) - timedelta(days=400)
        lead.created_at, lead.last_activity_at = old, old
        await session.commit()
    await as_partner(client, partner)
    retry = await client.post(
        "/api/v1/partner/clients", json={**body, "email": "lina.new@example.com"}
    )
    assert retry.json()["status"] == "registered"

    await as_staff(client, admin)
    rows = (await client.get("/api/v1/b2b/clients", params={"partner_id": partner["id"]})).json()[
        "items"
    ]
    assert len(rows) == 1 and rows[0]["lead_id"] != direct_id
    lead = (await client.get(f"/api/v1/leads/{rows[0]['lead_id']}")).json()
    assert lead["is_duplicate"] is True  # same person as TEG's old lead, linked as usual
    # The agent still sees their own (old) lead; not the partner's.
    await as_staff(client, agent)
    assert (await client.get(f"/api/v1/leads/{direct_id}")).status_code == 200
    assert (await client.get(f"/api/v1/leads/{rows[0]['lead_id']}")).status_code == 404


async def test_override_of_a_teg_lead_moves_it_to_the_partnerships_queue(client, setup, make_user):
    admin = await make_user("administrator")
    agent = await make_user("agent")
    await as_staff(client, admin)
    email = f"rami.{uuid.uuid4().hex[:6]}@example.com"
    direct = (
        await client.post(
            "/api/v1/leads",
            json={"first_name": "Rami", "email": email, "owner_user_id": str(agent.id)},
        )
    ).json()
    partner = await setup["make_partner"]()
    await as_partner(client, partner)
    await client.post(
        "/api/v1/partner/clients",
        json=client_body(setup["programmes"][0], full_name="Rami K", email=email),
    )
    await as_staff(client, admin)
    claim = next(
        c
        for c in (await client.get("/api/v1/b2b/duplicates")).json()
        if c["claimant_id"] == partner["id"]
    )
    done = await client.post(
        f"/api/v1/b2b/duplicates/{claim['id']}/resolve",
        json={"action": "override", "reason": "Client confirmed the partner referred them"},
    )
    assert done.status_code == 204, done.text
    lead = (await client.get(f"/api/v1/leads/{direct['id']}")).json()
    assert lead["partner"]["partner_id"] == partner["id"] and lead["owner"] is None
    await as_staff(client, agent)
    assert (await client.get(f"/api/v1/leads/{direct['id']}")).status_code == 404


async def test_only_active_partners_register_and_must_pick_an_engagement(client, setup):
    pending = await setup["make_partner"](status="under_review")
    await as_partner(client, pending)
    refused = await client.post("/api/v1/partner/clients", json=client_body(setup["programmes"][0]))
    assert refused.status_code == 403 and refused.json()["code"] == "partner_not_active"

    both = await setup["make_partner"](engagements=("b2b_collaborator", "submission_agent"))
    await as_partner(client, both)
    unclear = await client.post("/api/v1/partner/clients", json=client_body(setup["programmes"][0]))
    assert unclear.status_code == 422 and unclear.json()["code"] == "engagement_required"
    chosen = await client.post(
        "/api/v1/partner/clients",
        json=client_body(
            setup["programmes"][0], engagement_id=both["engagements"]["submission_agent"]
        ),
    )
    assert chosen.status_code == 201 and chosen.json()["engagement_type"] == "submission_agent"


@pytest.fixture
def email_fake():
    from app.core.config import get_settings
    from app.integrations import email as email_module

    config = get_settings()
    saved = config.resend_api_key
    config.resend_api_key = "test-key"
    fake = email_module.FakeEmail()
    email_module.use_email(fake)
    yield fake
    email_module.use_email(None)
    config.resend_api_key = saved


@pytest.mark.parametrize("clients", ["keep", "release"])
async def test_only_super_admin_terminates_with_notice(
    client, setup, make_user, email_fake, clients
):
    partner = await setup["make_partner"]()
    await as_partner(client, partner)
    body = client_body(setup["programmes"][0])
    assert (await client.post("/api/v1/partner/clients", json=body)).status_code == 201

    url = f"/api/v1/b2b/partners/{partner['id']}/terminate"
    for role in ("partnerships_manager", "administrator"):
        await as_staff(client, await make_user(role))
        refused = await client.post(url, json={"note": "Ending it", "clients": clients})
        assert refused.status_code == 403, role

    await as_staff(client, await make_user("super_admin"))
    no_choice = await client.post(url, json={"note": "Ending it"})
    assert no_choice.status_code == 422 and no_choice.json()["code"] == "clients_choice"
    done = await client.post(url, json={"note": "Partner asked to end", "clients": clients})
    assert done.status_code == 200, done.text
    profile = done.json()
    assert profile["status"] == "terminated" and profile["termination_effective_at"]
    again = await client.post(url, json={"note": "Again", "clients": clients})
    assert again.status_code == 409

    notice = email_fake.sent[-1]
    assert notice.subject == "Notice of termination of your TEG partnership"
    assert (
        "thirty (30) days' notice" in notice.text
        and "no longer register new clients" in notice.text
    )
    assert ("remain credited to you" in notice.text) is (clients == "keep")
    assert "Partner asked to end" not in notice.text  # the reason stays internal

    rows = (await client.get("/api/v1/b2b/clients", params={"partner_id": partner["id"]})).json()
    assert rows["total"] == (1 if clients == "keep" else 0)

    await as_partner(client, partner)
    blocked = await client.post("/api/v1/partner/clients", json=client_body(setup["programmes"][0]))
    assert blocked.status_code == 403 and blocked.json()["code"] == "partner_not_active"
    mine = (await client.get("/api/v1/partner/clients")).json()
    assert mine[0]["status"] == ("registered" if clients == "keep" else "released")
    app = (await client.get("/api/v1/partner/application")).json()
    assert app["status"] == "terminated" and app["termination_effective_at"]
