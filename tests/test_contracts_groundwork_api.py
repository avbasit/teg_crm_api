"""Client contracts phase C0 (migration 0043): client details, TEG signatory, Visit Visa, rights."""

import uuid

import pytest
from sqlalchemy import select, text

from app.models.leads import Activity, Contact, Lead
from tests.test_processing_p1_api import sign_in
from tests.test_two_factor_api import key  # noqa: F401 - fixture


async def new_lead(client, email: str | None = None) -> str:
    body = {"first_name": "Contract", "last_name": uuid.uuid4().hex[:6]}
    body["email"] = email or f"c{uuid.uuid4().hex[:10]}@example.com"
    made = await client.post("/api/v1/leads", json=body)
    assert made.status_code == 201, made.text
    return made.json()["id"]


@pytest.mark.anyio
@pytest.mark.live_db
async def test_client_details_live_on_the_contact(
    client,
    make_user,
    db_session_factory,
    key,  # noqa: ARG001, F811
):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    email = f"c{uuid.uuid4().hex[:10]}@example.com"
    first = await new_lead(client, email)
    second = await new_lead(client, email)  # same person enquires again

    empty = await client.get(f"/api/v1/leads/{first}/client-details")
    assert empty.status_code == 200, empty.text
    assert empty.json()["address"] is None
    assert empty.json()["shared_with"] == 1

    saved = await client.put(
        f"/api/v1/leads/{first}/client-details",
        json={
            "address": "Villa 4, Street 12\nAl Barsha, Dubai",
            "address_country": "AE",
            "guardian_name": "Sara Khan",
            "guardian_relationship": "mother",
            "guardian_email": "Sara.Khan@Example.com",
            "guardian_phone": "+971501112233",
            "guardian_id_number": "P1234567",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["guardian_email"] == "sara.khan@example.com"

    shared = (await client.get(f"/api/v1/leads/{second}/client-details")).json()
    assert shared["address_country"] == "AE"
    assert shared["guardian_id_number"] == "P1234567"

    async with db_session_factory() as session:
        lead = await session.get(Lead, uuid.UUID(first))
        assert lead is not None
        contact = await session.get(Contact, lead.contact_id)
        assert contact is not None and contact.guardian_name == "Sara Khan"
        raw = await session.scalar(
            text("SELECT guardian_id_number FROM contacts WHERE id = :id"), {"id": contact.id}
        )
        assert raw and "P1234567" not in raw  # encrypted at rest
        activity = await session.scalar(
            select(Activity).where(Activity.lead_id == lead.id, Activity.type == "edit")
        )
        assert activity is not None
        assert activity.meta == {"client_details": ["address", "parent"]}

    # Blank strings clear; unchanged saves add no timeline entry.
    cleared = await client.put(
        f"/api/v1/leads/{first}/client-details",
        json={"address": "  ", "address_country": "AE"},
    )
    assert cleared.status_code == 200
    assert cleared.json()["address"] is None and cleared.json()["guardian_name"] is None
    again = await client.put(
        f"/api/v1/leads/{first}/client-details", json={"address_country": "AE"}
    )
    assert again.status_code == 200
    async with db_session_factory() as session:
        edits = (
            await session.scalars(
                select(Activity).where(
                    Activity.lead_id == uuid.UUID(first), Activity.type == "edit"
                )
            )
        ).all()
        assert len(edits) == 2

    bad = await client.put(
        f"/api/v1/leads/{first}/client-details",
        json={"guardian_relationship": "uncle", "address_country": "uae"},
    )
    assert bad.status_code == 422


@pytest.mark.anyio
@pytest.mark.live_db
async def test_client_details_follow_lead_scope(client, make_user):
    agent = await make_user("agent")
    other = await make_user("agent")
    await sign_in(client, agent)
    lead = await new_lead(client)
    await sign_in(client, other)
    assert (await client.get(f"/api/v1/leads/{lead}/client-details")).status_code == 404
    put = await client.put(f"/api/v1/leads/{lead}/client-details", json={})
    assert put.status_code == 404


@pytest.mark.anyio
@pytest.mark.live_db
async def test_contract_settings_and_signatory(client, make_user):
    admin = await make_user("super_admin")
    administrator = await make_user("administrator")
    agent = await make_user("agent")

    await sign_in(client, agent)
    assert (await client.get("/api/v1/contracts/settings")).status_code == 403

    await sign_in(client, administrator)
    current = await client.get("/api/v1/contracts/settings")
    assert current.status_code == 200, current.text
    body = current.json()
    assert body["company_name"] == "T E G Management Consultancy Co. LLC"
    assert str(admin.id) in {o["id"] for o in body["signatory_options"]}
    assert str(administrator.id) not in {o["id"] for o in body["signatory_options"]}

    refused = await client.put(
        "/api/v1/contracts/settings",
        json={"company_name": "TEG", "signatory_user_id": str(administrator.id)},
    )
    assert refused.status_code == 422
    assert refused.json()["code"] == "invalid_signatory"

    saved = await client.put(
        "/api/v1/contracts/settings",
        json={
            "company_name": "T E G Management Consultancy Co. LLC",
            "company_address": "Office 1201, Business Bay, Dubai, UAE",
            "licence_number": "1234567",
            "signatory_user_id": str(admin.id),
            "signatory_title": "Managing Director",
        },
    )
    assert saved.status_code == 200, saved.text
    out = saved.json()
    assert out["signatory_name"] == admin.full_name
    assert out["complete"] is True


@pytest.mark.anyio
@pytest.mark.live_db
async def test_visit_visa_and_contract_rights(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programmes = (await client.get("/api/v1/settings/programs")).json()
    visits = {p["code"]: p for p in programmes if p["category"] == "visit_visa"}
    assert set(visits) >= {"VV_SCHENGEN", "VV_USA", "VV_UK", "VV_CA", "VV_AU", "VV_MY"}
    assert not any(p["offered_to_partners"] for p in visits.values())

    # A file on a visit visa opens straight away (general stage list) and is numbered VIS.
    made = await client.post(
        "/api/v1/processing/files",
        json={"client_name": "Visit Client", "program_id": visits["VV_UK"]["id"]},
    )
    assert made.status_code == 201, made.text
    assert "-VIS-" in made.json()["file_number"]

    me = (await client.get("/api/v1/auth/me")).json()
    assert me["permissions"]["contracts.all"]["view"] is True
    assert me["permissions"]["settings.contracts"]["edit"] is True
    menu_keys = {m["key"] for m in me["menus"]}
    assert "contracts" not in menu_keys  # the Contracts screen arrives in phase C3
