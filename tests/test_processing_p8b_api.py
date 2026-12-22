"""Processing P8 part 2a: valid-until dates, renewal reminders, renewal files, company link."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.business import Alert, BusinessEntity
from app.models.processing import ProcessingFile
from app.services.processing_rules import local_date
from tests.test_processing_p1_api import sign_in
from tests.test_processing_p3_api import (  # noqa: F401 - the drive fixture
    drive,
    open_file,
    patch,
    programme,
    save_checklist,
    upload,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]


async def set_status(db_session_factory, file_id: str, status: str) -> None:
    async with db_session_factory() as session:
        file = await session.get(ProcessingFile, uuid.UUID(file_id))
        file.status, file.closed_at = status, datetime.now(UTC)
        await session.commit()


async def alerts(db_session_factory, file_id: str) -> list[Alert]:
    async with db_session_factory() as session:
        return list(
            (
                await session.scalars(select(Alert).where(Alert.subject_id == uuid.UUID(file_id)))
            ).all()
        )


async def test_valid_until_reminders_and_renewal_file(  # noqa: PLR0915 - one story
    client,
    make_user,
    db_session_factory,
    drive,  # noqa: F811
):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    prog = await programme(client)
    await save_checklist(
        client, prog["id"], [{"name": "Passport", "applies_to": "everyone", "is_passport": True}]
    )
    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    path = f"/api/v1/processing/files/{file['id']}"
    spouse = await client.post(
        f"{path}/applicants", json={"full_name": "Sara Spouse", "relationship": "spouse"}
    )
    assert spouse.status_code == 201, spouse.text
    tab = (await client.get(f"{path}/documents")).json()
    main_passport = tab["groups"][0]["documents"][0]
    await upload(client, drive, main_passport["id"], b"%PDF-1.4 passport main")
    later = (date.today() + timedelta(days=900)).isoformat()
    verified = await patch(client, main_passport["id"], status="verified", expires_on=later)
    assert verified.status_code == 200, verified.text

    # Not renewable while active (no Renewal due stage); then completed.
    detail = (await client.get(path)).json()
    assert detail["allowed"]["renewal"] is False and detail["allowed"]["valid_until"] is True
    await set_status(db_session_factory, file["id"], "completed")
    applicants = {a["relationship"]: a["id"] for a in detail["applicants"]}
    today = local_date(datetime.now(UTC))
    saved = await client.put(
        f"{path}/valid-until",
        json={
            "items": [
                {"applicant_id": applicants["main"], "valid_until": str(today + timedelta(20))},
                {"applicant_id": applicants["spouse"], "valid_until": str(today + timedelta(70))},
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["renewal"]["next_valid_until"] == str(today + timedelta(days=20))
    assert body["allowed"]["renewal"] is True and body["allowed"]["edit"] is False

    # Reminders: 30-day level for the case manager, escalated to the Head of Processing.
    raised = {(a.phase, a.recipient_user_id) for a in await alerts(db_session_factory, file["id"])}
    assert ("renewal", manager.id) in raised and ("renewal_hop", head.id) in raised

    # Processing › Renewals (case manager's own files) and the report windows.
    await sign_in(client, manager)
    listed = await client.get("/api/v1/processing/renewals", params={"mine": True})
    assert listed.status_code == 200, listed.text
    [row] = [r for r in listed.json()["rows"] if r["file_id"] == file["id"]]
    assert row["days_left"] == 20 and len(row["applicants"]) == 2 and row["renewal_file"] is None
    assert listed.json()["counts"]["within_30"] >= 1
    await sign_in(client, admin)
    report = (
        await client.get("/api/v1/processing/reports", params={"program_id": prog["id"]})
    ).json()
    assert report["renewals"][0] == {
        "name": "All programmes", "expired": 0, "within_30": 1, "within_60": 1, "within_90": 1,
    }  # fmt: skip

    # Open renewal file: applicants and the verified passport (a Drive copy) come over.
    before = set(drive.files)
    opened = await client.post(f"{path}/renewal", json={})
    assert opened.status_code == 201, opened.text
    new = opened.json()
    assert new["renewal"]["renewal_of"]["file_number"] == file["file_number"]
    assert sorted(a["full_name"] for a in new["applicants"]) == sorted(
        [file["client_name"], "Sara Spouse"]
    )
    assert all(a["valid_until"] is None for a in new["applicants"])
    new_tab = (await client.get(f"/api/v1/processing/files/{new['id']}/documents")).json()
    copied = next(
        d
        for g in new_tab["groups"]
        if g["applicant"] and g["applicant"]["relationship"] == "main"
        for d in g["documents"]
    )
    assert copied["status"] == "verified" and copied["expires_on"] == later
    assert len(copied["versions"]) == 1
    assert len(set(drive.files) - before) == 1  # its own copy in Drive

    old = (await client.get(path)).json()
    assert [r["file_number"] for r in old["renewal"]["renewals"]] == [new["file_number"]]
    assert old["allowed"]["renewal"] is False
    left = [
        a for a in await alerts(db_session_factory, file["id"]) if a.phase.startswith("renewal")
    ]
    assert left and all(a.cancelled_at is not None for a in left)  # reminders stopped
    again = await client.post(f"{path}/renewal", json={})
    assert again.status_code == 409 and again.json()["code"] == "renewal_exists"
    listed = (await client.get("/api/v1/processing/renewals")).json()
    [row] = [r for r in listed["rows"] if r["file_id"] == file["id"]]
    assert row["renewal_file"]["file_number"] == new["file_number"]

    # A refused file has nothing to renew.
    other = await open_file(client, prog["id"])
    await set_status(db_session_factory, other["id"], "refused")
    refused = await client.put(
        f"/api/v1/processing/files/{other['id']}/valid-until",
        json={
            "items": [{"applicant_id": other["applicants"][0]["id"], "valid_until": "2030-01-01"}]
        },
    )
    assert refused.status_code == 422 and refused.json()["code"] == "not_renewable"


async def test_company_link(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    prog = await programme(client)
    needs = await client.patch(
        f"/api/v1/settings/programs/{prog['id']}", json={"needs_company": True}
    )
    assert needs.status_code == 200 and needs.json()["needs_company"] is True
    file = await open_file(client, prog["id"])
    path = f"/api/v1/processing/files/{file['id']}"
    detail = (await client.get(path)).json()
    assert detail["needs_company"] is True and detail["company"] is None
    async with db_session_factory() as session:
        row = await session.get(ProcessingFile, uuid.UUID(file["id"]))
        entity = BusinessEntity(
            organization_id=row.organization_id,
            lead_id=row.lead_id,
            client_name=file["client_name"],
            company_name="Amira Trading FZ-LLC",
            country="AE",
            city="Dubai",
            jurisdiction_type="freezone",
            jurisdiction_name="IFZA",
            registration_date=date(2026, 1, 10),
            renewal_date=date(2027, 1, 10),
            ct_registered_by_teg=False,
            vat_registered_by_teg=False,
        )
        session.add(entity)
        await session.commit()
        entity_id = str(entity.id)

    options = (await client.get(f"{path}/companies")).json()["items"]
    assert [o["company_name"] for o in options] == ["Amira Trading FZ-LLC"]
    found = (await client.get(f"{path}/companies", params={"search": "amira trad"})).json()
    assert found["items"][0]["id"] == entity_id
    linked = await client.put(f"{path}/company", json={"business_entity_id": entity_id})
    assert linked.status_code == 200, linked.text
    assert linked.json()["company"]["renewal_date"] == "2027-01-10"
    applicant = linked.json()["applicants"][0]["id"]
    await client.put(
        f"{path}/valid-until",
        json={"items": [{"applicant_id": applicant, "valid_until": "2028-03-01"}]},
    )
    company = (await client.get(f"/api/v1/business-entities/{entity_id}")).json()
    [visa] = company["visa_files"]
    assert visa["file_number"] == file["file_number"]
    assert visa["applicants"][0]["valid_until"] == "2028-03-01"
    timeline = (await client.get(f"{path}/timeline")).json()
    assert {"company_linked", "valid_until_set"} <= {t["type"] for t in timeline}
    unlinked = await client.put(f"{path}/company", json={"business_entity_id": None})
    assert unlinked.json()["company"] is None
