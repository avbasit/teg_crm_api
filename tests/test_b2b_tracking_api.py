"""B2B phase B3: milestones, updates, document requests, commissions, amendments, bell."""

import uuid

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"
PARTNER_PASSWORD = "Partner-Pass-2026"
PDF = b"%PDF-1.4\n% test\n" + b"z" * 300


@pytest.fixture
def fakes():
    from app.core.config import get_settings
    from app.integrations import drive as drive_module
    from app.integrations import email as email_module

    config = get_settings()
    saved = config.resend_api_key
    config.resend_api_key = "test-key"
    drive, email = drive_module.FakeDrive(), email_module.FakeEmail()
    drive_module.use_drive(drive)
    email_module.use_email(email)
    yield drive, email
    drive_module.use_drive(None)
    email_module.use_email(None)
    config.resend_api_key = saved


@pytest.fixture
async def world(db_session_factory):
    """Two programmes and a factory for an active partner with an active agreement + Annex 1."""
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.models import (
        AgreementAnnex,
        AgreementCommission,
        AgreementTemplate,
        Organization,
        Partner,
        PartnerAgreement,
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
                code=f"B3T{uuid.uuid4().hex[:6]}".upper(),
                name=f"Zeta Track {i}",
                is_active=True,
            )
            for i in (1, 2)
        ]
        session.add_all(programmes)
        template = await session.scalar(
            select(AgreementTemplate).where(
                AgreementTemplate.organization_id == org.id,
                AgreementTemplate.engagement_type == "b2b_collaborator",
                AgreementTemplate.is_active.is_(True),
            )
        )
        await session.commit()
        org_id, template_id = org.id, template.id
        programme_ids = [p.id for p in programmes]
        programme_names = [p.name for p in programmes]

    async def make_partner():
        async with db_session_factory() as session:
            partner = Partner(
                organization_id=org_id,
                code=f"P-B{uuid.uuid4().hex[:5]}",
                partner_type="company",
                legal_name=f"Tracker {uuid.uuid4().hex[:4]}",
                signatory_name="Sam",
                status="active",
                address={"line1": "1", "city": "Dubai", "country": "UAE"},
            )
            session.add(partner)
            await session.flush()
            email = f"t{uuid.uuid4().hex[:8]}@example.com"
            session.add(
                PartnerUser(
                    organization_id=org_id,
                    partner_id=partner.id,
                    email=email,
                    password_hash=hash_password(PARTNER_PASSWORD),
                    status="active",
                )
            )
            engagement = PartnerEngagement(
                organization_id=org_id,
                partner_id=partner.id,
                engagement_type="b2b_collaborator",
                status="active",
            )
            session.add(engagement)
            await session.flush()
            session.add(
                PartnerEngagementProgram(engagement_id=engagement.id, program_id=programme_ids[0])
            )
            agreement = PartnerAgreement(
                organization_id=org_id,
                engagement_id=engagement.id,
                template_id=template_id,
                reference=f"TEG-B2B-2026-{uuid.uuid4().int % 9000 + 1000}",
                version=1,
                status="active",
            )
            session.add(agreement)
            await session.flush()
            annex = AgreementAnnex(
                organization_id=org_id, agreement_id=agreement.id, version=1, status="active"
            )
            session.add(annex)
            await session.flush()
            session.add(
                AgreementCommission(
                    annex_id=annex.id,
                    program_id=programme_ids[0],
                    program_name=programme_names[0],
                    rate_type="percent",
                    rate_value=10,
                )
            )
            await session.commit()
            return {
                "id": str(partner.id),
                "email": email,
                "engagement": str(engagement.id),
                "agreement": str(agreement.id),
            }

    return {"programmes": [str(p) for p in programme_ids], "make_partner": make_partner}


async def as_partner(client, partner):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/partner/auth/login",
        json={"email": partner["email"], "password": PARTNER_PASSWORD},
    )
    assert r.status_code == 200, r.text


async def as_staff(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text


async def register(client, programme) -> dict:
    unique = uuid.uuid4().hex[:6]
    r = await client.post(
        "/api/v1/partner/clients",
        json={
            "full_name": "Nadia Rahman",
            "phone": f"+97152{int(unique, 16) % 10**7:07d}",
            "email": f"nadia.{unique}@example.com",
            "nationality": "Bangladeshi",
            "residence_country": "United Arab Emirates",
            "program_id": programme,
            "consent": True,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def lead_of(client, partner_id) -> str:
    rows = (await client.get("/api/v1/b2b/clients", params={"partner_id": partner_id})).json()
    return rows["items"][0]["lead_id"]


async def test_milestones_follow_the_rules_and_reach_the_partner(client, world, make_user, fakes):
    _drive, email = fakes
    partner = await world["make_partner"]()
    await as_partner(client, partner)
    reg = await register(client, world["programmes"][0])

    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    lead_id = await lead_of(client, partner["id"])
    url = f"/api/v1/b2b/clients/{lead_id}"
    panel = (await client.get(f"{url}/panel")).json()
    assert panel["milestone"] is None
    assert panel["allowed"] == ["in_communication", "not_interested", "not_eligible"]

    skip = await client.post(f"{url}/milestone", json={"milestone": "paid"})
    assert skip.status_code == 422 and skip.json()["code"] == "milestone_not_allowed"
    for step in ("in_communication", "signed"):
        moved = await client.post(f"{url}/milestone", json={"milestone": step})
        assert moved.status_code == 200, moved.text
    panel = moved.json()
    assert panel["allowed"] == ["paid", "not_paid"]  # Rejected/Withdrawn only from Paid onward
    assert (
        await client.post(f"{url}/milestone", json={"milestone": "withdrawn"})
    ).status_code == 422
    paid = await client.post(
        f"{url}/milestone", json={"milestone": "paid", "message": "Payment received, thank you."}
    )
    assert paid.json()["allowed"] == ["stage_1", "approved", "rejected", "withdrawn"]
    assert email.sent[-1].subject == "Update on Nadia Rahman: Paid"
    assert "Payment received" in email.sent[-1].text

    shared = await client.post(
        f"{url}/updates", json={"message": "Documents submitted to the unit."}
    )
    assert shared.status_code == 200
    # A Super Admin may correct; a Partnerships Manager may not.
    assert (
        await client.post(f"{url}/milestone", json={"milestone": "in_communication"})
    ).status_code == 422
    await as_staff(client, await make_user("super_admin"))
    fixed = await client.post(f"{url}/milestone", json={"milestone": "stage_3"})
    assert fixed.status_code == 200 and fixed.json()["milestone"] == "stage_3"

    # The partner's timeline: milestones and shared messages, never staff names.
    await as_partner(client, partner)
    detail = (await client.get(f"/api/v1/partner/clients/{reg['id']}")).json()
    assert detail["milestone"] == "stage_3" and detail["milestone_label"] == "Process stage 3"
    kinds = [e["type"] for e in detail["timeline"]]
    assert kinds.count("partner_milestone_changed") == 4 and "partner_update_shared" in kinds
    assert all(e["by"] is None for e in detail["timeline"])
    assert any(e["message"] == "Documents submitted to the unit." for e in detail["timeline"])

    # Emails can be switched off per client.
    off = await client.patch(f"/api/v1/partner/clients/{reg['id']}", json={"notify": False})
    assert off.json()["notify"] is False
    sent = len(email.sent)
    await as_staff(client, pm)
    await client.post(f"{url}/updates", json={"message": "Quiet update"})
    assert len(email.sent) == sent

    dashboard = None
    await as_partner(client, partner)
    dashboard = (await client.get("/api/v1/partner/dashboard")).json()
    assert dashboard["clients"] == 1 and dashboard["counts"] == {"stage_3": 1}
    assert dashboard["recent"][0]["client_name"] == "Nadia Rahman"


async def test_document_requests_round_trip(client, world, make_user, fakes):
    drive, email = fakes
    partner = await world["make_partner"]()
    other = await world["make_partner"]()
    await as_partner(client, partner)
    reg = await register(client, world["programmes"][0])

    admin = await make_user("administrator")
    await as_staff(client, admin)
    lead_id = await lead_of(client, partner["id"])
    asked = await client.post(
        f"/api/v1/b2b/clients/{lead_id}/document-requests",
        json={"title": "Bank statement (6 months)", "note": "Certified copy please."},
    )
    assert asked.status_code == 200, asked.text
    assert email.sent[-1].subject == "Document needed for Nadia Rahman"

    await as_partner(client, partner)
    request_id = (await client.get(f"/api/v1/partner/clients/{reg['id']}")).json()["requests"][0][
        "id"
    ]
    ticket = (
        await client.post(
            f"/api/v1/partner/requests/{request_id}/upload",
            json={"file_name": "bank.pdf", "mime_type": "application/pdf", "size_bytes": len(PDF)},
        )
    ).json()
    file = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], PDF)
    assert any(n.startswith("Nadia Rahman") for n, _ in drive.folders.values())  # Clients/<client>
    # Another partner can't answer it.
    await as_partner(client, other)
    stolen = await client.post(
        f"/api/v1/partner/requests/{request_id}/complete",
        json={"document_id": ticket["document_id"], "drive_file_id": file.id},
    )
    assert stolen.status_code == 404
    await as_partner(client, partner)
    done = await client.post(
        f"/api/v1/partner/requests/{request_id}/complete",
        json={"document_id": ticket["document_id"], "drive_file_id": file.id},
    )
    assert done.status_code == 204, done.text

    await as_staff(client, admin)
    panel = (await client.get(f"/api/v1/b2b/clients/{lead_id}/panel")).json()
    req = panel["requests"][0]
    assert req["status"] == "fulfilled" and req["file_name"].startswith("P-B")
    got = await client.get(f"/api/v1/b2b/documents/{req['document_id']}/file")
    assert got.status_code == 200 and got.content == PDF
    bell = (await client.get("/api/v1/notifications")).json()
    assert any(
        i["title"] == "Partner uploaded a document" and i["lead_id"] == lead_id
        for i in bell["items"]
    )


async def test_programmes_added_by_annex_amendment(client, world, make_user, fakes):
    drive, _email = fakes
    partner = await world["make_partner"]()
    await as_partner(client, partner)
    tab = (await client.get("/api/v1/partner/commissions")).json()
    assert len(tab) == 1 and tab[0]["in_force"]["version"] == 1 and tab[0]["pending"] is None
    # Not in the agreement yet.
    second = world["programmes"][1]
    r = await client.post(
        "/api/v1/partner/clients",
        json={
            "full_name": "Ali Raza",
            "phone": "+971501110000",
            "email": "ali.r@example.com",
            "nationality": "Pakistani",
            "residence_country": "UAE",
            "program_id": second,
            "consent": True,
        },
    )
    assert r.status_code == 422

    asked = await client.post(
        f"/api/v1/partner/engagements/{partner['engagement']}/programmes",
        json={"program_ids": [second]},
    )
    assert asked.status_code == 200, asked.text
    pending = asked.json()[0]["pending"]
    assert pending["version"] == 2 and pending["reason"] == "programmes_added"
    assert len(pending["rows"]) == 2 and pending["status"] == "pending_signature"
    again = await client.post(
        f"/api/v1/partner/engagements/{partner['engagement']}/programmes",
        json={"program_ids": [second]},
    )
    assert again.status_code == 409 and again.json()["code"] == "amendment_pending"
    pdf = await client.get(f"/api/v1/partner/documents/{pending['generated_doc_id']}/file")
    assert pdf.content.startswith(b"%PDF")
    app = (await client.get("/api/v1/partner/application")).json()
    assert app["engagements"][0]["agreement"]["amendments"] == []  # not executed yet

    ticket = (
        await client.post(
            f"/api/v1/partner/annexes/{pending['id']}/upload",
            json={"file_name": "a.pdf", "mime_type": "application/pdf", "size_bytes": len(PDF)},
        )
    ).json()
    file = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], PDF)
    signed = await client.post(
        f"/api/v1/partner/annexes/{pending['id']}/signed",
        json={"document_id": ticket["document_id"], "drive_file_id": file.id},
    )
    assert signed.status_code == 204, signed.text

    pm = await make_user("partnerships_manager")
    await as_staff(client, pm)
    queue = (await client.get("/api/v1/b2b/applications")).json()
    row = next(r for r in queue if r.get("annex_id") == pending["id"])
    assert row["kind"] == "annex" and row["annex_version"] == 2
    assert any(
        i["title"] == "Signed Annex 1 amendment to review"
        for i in (await client.get("/api/v1/notifications")).json()["items"]
    )
    assert (
        await client.post(f"/api/v1/b2b/annexes/{pending['id']}/approve", json={})
    ).status_code == 204
    ticket = (
        await client.post(
            f"/api/v1/b2b/annexes/{pending['id']}/countersign-upload",
            json={"file_name": "c.pdf", "mime_type": "application/pdf", "size_bytes": len(PDF)},
        )
    ).json()
    file = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], PDF)
    done = await client.post(
        f"/api/v1/b2b/annexes/{pending['id']}/countersigned",
        json={"document_id": ticket["document_id"], "drive_file_id": file.id},
    )
    assert done.status_code == 204, done.text

    await as_partner(client, partner)
    tab = (await client.get("/api/v1/partner/commissions")).json()[0]
    assert tab["in_force"]["version"] == 2 and tab["pending"] is None
    assert [v["status"] for v in tab["versions"]] == ["active", "superseded"]
    assert len(tab["programmes"]) == 2
    # Agreements & details: the executed Annex 1 v2 with both programmes and its PDF.
    agreement = (await client.get("/api/v1/partner/application")).json()["engagements"][0][
        "agreement"
    ]
    [executed] = agreement["amendments"]
    assert executed["version"] == 2 and executed["status"] == "active"
    assert len(executed["rows"]) == 2 and executed["countersigned_doc_id"]
    copy = await client.get(f"/api/v1/partner/documents/{executed['countersigned_doc_id']}/file")
    assert copy.status_code == 200
    now_ok = await client.post(
        "/api/v1/partner/clients",
        json={
            "full_name": "Ali Raza",
            "phone": "+971501110000",
            "email": "ali.r@example.com",
            "nationality": "Pakistani",
            "residence_country": "UAE",
            "program_id": second,
            "consent": True,
        },
    )
    assert now_ok.status_code == 201


async def test_rate_amendment_is_issued_by_admins_only(client, world, make_user, fakes):
    _drive, email = fakes
    partner = await world["make_partner"]()
    url = f"/api/v1/b2b/agreements/{partner['agreement']}/amendment"
    await as_staff(client, await make_user("partnerships_manager"))
    assert (await client.post(url, json={})).status_code == 403
    await as_staff(client, await make_user("administrator"))
    issued = await client.post(url, json={})
    assert issued.status_code == 204, issued.text
    assert email.sent[-1].subject == "Your Annex 1 has been updated"
    assert (await client.post(url, json={})).status_code == 409  # one at a time
    profile = (await client.get(f"/api/v1/b2b/partners/{partner['id']}")).json()
    amendments = profile["engagements"][0]["agreement"]["amendments"]
    assert amendments[0]["version"] == 2 and amendments[0]["reason"] == "rate_changed"


async def test_partner_client_follows_the_processing_file(client, world, make_user, fakes):
    _drive, email = fakes
    partner = await world["make_partner"]()
    await as_partner(client, partner)
    await register(client, world["programmes"][0])

    await as_staff(client, await make_user("super_admin"))
    lead_id = await lead_of(client, partner["id"])
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{world['programmes'][0]}",
        json={"stages": [{"name": "Onboarding"},
                         {"name": "Documents", "partner_milestone": "stage_1"},
                         {"name": "Filed", "partner_milestone": "stage_3"}]},
    )  # fmt: skip
    assert saved.status_code == 200, saved.text
    won = next(
        s["id"]
        for s in (await client.get("/api/v1/settings/lead-statuses")).json()
        if s["reference"] == "deal_closed"
    )
    await client.post(
        f"/api/v1/leads/{lead_id}/activities", json={"type": "call", "outcome": "answered"}
    )
    assert (
        await client.patch(f"/api/v1/leads/{lead_id}/status", json={"status_id": won})
    ).status_code == 200
    opened = await client.post(f"/api/v1/leads/{lead_id}/processing-files", json={})
    assert opened.status_code == 201, opened.text
    file = opened.json()
    assert file["partner"]["id"] == partner["id"]
    stages = {s["name"]: s["id"] for s in file["stages"]}
    move = f"/api/v1/processing/files/{file['id']}/stage"
    panel = f"/api/v1/b2b/clients/{lead_id}/panel"

    await client.post(move, json={"to_stage_id": stages["Documents"]})
    assert (await client.get(panel)).json()["milestone"] == "stage_1"
    assert email.sent[-1].subject == "Update on Nadia Rahman: Process stage 1"
    await client.post(move, json={"to_stage_id": stages["Filed"]})
    assert (await client.get(panel)).json()["milestone"] == "stage_3"
    # Moving the file back never moves the partner's client back.
    await client.post(move, json={"to_stage_id": stages["Documents"]})
    await client.post(move, json={"to_stage_id": stages["Filed"]})
    assert (await client.get(panel)).json()["milestone"] == "stage_3"
