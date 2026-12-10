"""B2B Phase B1: partner sign-up, application, KYC, agreements, review, countersignature.

Google Drive and email are replaced by in-memory fakes (same interfaces as the real clients).
"""

import re
import uuid

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"
PARTNER_PASSWORD = "Partner-Pass-2026"
PDF = b"%PDF-1.4\n% test file\n" + b"x" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"y" * 100


@pytest.fixture
def fakes():
    """Fake Drive and email for the test; real email 'configured' so sends are logged as sent."""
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
async def programmes(db_session_factory):
    """Two active programmes for the partner to choose."""
    from sqlalchemy import select

    from app.models import Organization, Program

    async with db_session_factory() as session:
        org = await session.scalar(select(Organization).where(Organization.slug == "teg"))
        made = [
            Program(
                organization_id=org.id,
                code=f"B2BT{uuid.uuid4().hex[:6]}",
                name=f"Zeta Golden Visa {i}",
                country="PT",
                is_active=True,
            )
            for i in (1, 2)
        ]
        session.add_all(made)
        await session.commit()
        return [str(p.id) for p in made]


async def staff_sign_in(client, user):
    client.cookies.clear()
    response = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def link_token(email, kind: str) -> str:
    message = email.sent[-1]
    match = re.search(rf"/partner/{kind}\?token=([A-Za-z0-9_\-]+)", message.text)
    assert match, message.text
    return match.group(1)


async def new_partner(client, email, address: str | None = None) -> str:
    """Sign up and verify; the client then holds the partner cookie. Returns the login email."""
    client.cookies.clear()
    address = address or f"p{uuid.uuid4().hex[:8]}@example.com"
    signed = await client.post(
        "/api/v1/partner/auth/signup", json={"email": address, "password": PARTNER_PASSWORD}
    )
    assert signed.status_code == 204, signed.text
    verified = await client.post(
        "/api/v1/partner/auth/verify-email", json={"token": link_token(email, "verify")}
    )
    assert verified.status_code == 200, verified.text
    return address


async def upload(
    client, drive, kind: str, data: bytes, mime: str = "application/pdf", agreement_id=None
) -> dict:
    ticket = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": kind,
            "file_name": f"{kind}.pdf",
            "mime_type": mime,
            "size_bytes": len(data),
            "agreement_id": agreement_id,
        },
    )
    assert ticket.status_code == 200, ticket.text
    body = ticket.json()
    file = drive.receive("fake-drive://" + body["upload_url"].rsplit("/", 1)[1], data)
    done = await client.post(
        f"/api/v1/partner/uploads/{body['document_id']}/complete",
        json={"drive_file_id": file.id, "agreement_id": agreement_id},
    )
    return {"response": done, "document_id": body["document_id"], "file_id": file.id}


COMPANY = {
    "partner_type": "company",
    "legal_name": "Acme Advisory LLC",
    "signatory_name": "Sam Lee",
    "contact_person_name": "Jo Khan",
    "contact_phone": "+971 50 123 4567",
    "contact_email": "office@acme.example",
    "address": {"line1": "Office 4", "city": "Dubai", "country": "United Arab Emirates"},
}


async def ready_to_generate(client, drive, programmes, *, both: bool = False) -> dict:
    engagements = {"b2b_collaborator": programmes}
    if both:
        engagements["submission_agent"] = programmes[:1]
    saved = await client.put(
        "/api/v1/partner/application", json={**COMPANY, "engagements": engagements}
    )
    assert saved.status_code == 200, saved.text
    assert (await upload(client, drive, "trade_licence", PDF))["response"].status_code == 200
    last = await upload(client, drive, "signatory_id", PNG, mime="image/png")
    assert last["response"].status_code == 200, last["response"].text
    return last["response"].json()


async def generate_and_submit(client, drive) -> dict:
    generated = await client.post(
        "/api/v1/partner/application/agreements", json={"declaration": True}
    )
    assert generated.status_code == 200, generated.text
    for engagement in generated.json()["engagements"]:
        signed = await upload(
            client, drive, "agreement_signed", PDF, agreement_id=engagement["agreement"]["id"]
        )
        assert signed["response"].status_code == 200, signed["response"].text
    submitted = await client.post("/api/v1/partner/application/submit", json={})
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def test_signup_verify_login_and_reset(client, fakes):
    drive, email = fakes
    address = f"p{uuid.uuid4().hex[:8]}@example.com"
    weak = await client.post(
        "/api/v1/partner/auth/signup", json={"email": address, "password": "short"}
    )
    assert weak.status_code == 422 and weak.json()["code"] == "weak_password"

    assert (
        await client.post(
            "/api/v1/partner/auth/signup", json={"email": address, "password": PARTNER_PASSWORD}
        )
    ).status_code == 204
    again = await client.post(
        "/api/v1/partner/auth/signup", json={"email": address.upper(), "password": PARTNER_PASSWORD}
    )
    assert again.status_code == 409 and again.json()["code"] == "email_taken"

    early = await client.post(
        "/api/v1/partner/auth/login", json={"email": address, "password": PARTNER_PASSWORD}
    )
    assert early.status_code == 403 and early.json()["code"] == "email_not_verified"

    verified = await client.post(
        "/api/v1/partner/auth/verify-email", json={"token": link_token(email, "verify")}
    )
    assert verified.status_code == 200 and verified.json()["code"].startswith("P-")
    assert verified.json()["status"] == "draft"
    reused = await client.post(
        "/api/v1/partner/auth/verify-email", json={"token": link_token(email, "verify")}
    )
    assert reused.status_code == 422 and reused.json()["code"] == "link_expired"

    me = await client.get("/api/v1/partner/auth/me")
    assert me.status_code == 200 and me.json()["email"] == address
    # A partner session is not a staff session.
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await client.get("/api/v1/b2b/applications")).status_code == 401

    assert (await client.post("/api/v1/partner/auth/logout", json={})).status_code == 204
    assert (await client.get("/api/v1/partner/auth/me")).status_code == 401

    wrong = await client.post(
        "/api/v1/partner/auth/login", json={"email": address, "password": "nope-nope-nope"}
    )
    assert wrong.status_code == 401

    # Unknown emails get the same answer as known ones.
    assert (
        await client.post(
            "/api/v1/partner/auth/forgot-password", json={"email": "nobody@example.com"}
        )
    ).status_code == 204
    assert (
        await client.post("/api/v1/partner/auth/forgot-password", json={"email": address})
    ).status_code == 204
    token = link_token(email, "reset")
    reset = await client.post(
        "/api/v1/partner/auth/reset-password",
        json={"token": token, "password": "Brand-New-Pass-77"},
    )
    assert reset.status_code == 204, reset.text
    old = await client.post(
        "/api/v1/partner/auth/login", json={"email": address, "password": PARTNER_PASSWORD}
    )
    assert old.status_code == 401
    new = await client.post(
        "/api/v1/partner/auth/login", json={"email": address, "password": "Brand-New-Pass-77"}
    )
    assert new.status_code == 200
    assert {m.subject for m in email.sent} >= {
        "Confirm your email for the TEG Partner Portal",
        "Reset your TEG Partner Portal password",
    }


async def test_lockout_after_five_failures(client, fakes):
    _drive, email = fakes
    address = await new_partner(client, email)
    client.cookies.clear()
    for _ in range(5):
        await client.post(
            "/api/v1/partner/auth/login", json={"email": address, "password": "wrong-password-x"}
        )
    locked = await client.post(
        "/api/v1/partner/auth/login", json={"email": address, "password": PARTNER_PASSWORD}
    )
    assert locked.status_code == 423


async def test_application_steps_and_file_checks(client, fakes, programmes):
    drive, email = fakes
    await new_partner(client, email)
    app = (await client.get("/api/v1/partner/application")).json()
    assert app["editable"] and "Choose Company or Individual." in app["missing"]
    assert {p["id"] for p in app["programmes"]} >= set(programmes)

    early = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": "trade_licence",
            "file_name": "a.pdf",
            "mime_type": "application/pdf",
            "size_bytes": 10,
        },
    )
    assert early.status_code == 422  # partner type and details first

    bad_phone = await client.put("/api/v1/partner/application", json={"contact_phone": "12"})
    assert bad_phone.status_code == 422 and bad_phone.json()["code"] == "invalid_phone"

    saved = await client.put(
        "/api/v1/partner/application",
        json={**COMPANY, "engagements": {"b2b_collaborator": programmes}},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["contact_phone"] == "+971501234567"
    assert body["required_documents"] == ["trade_licence", "signatory_id"]
    assert any("Trade licence" in m or "trade licence" in m for m in body["missing"])

    wrong_kind = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": "id_passport",
            "file_name": "a.pdf",
            "mime_type": "application/pdf",
            "size_bytes": 10,
        },
    )
    assert wrong_kind.status_code == 422 and wrong_kind.json()["code"] == "invalid_kind"
    too_big = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": "trade_licence",
            "file_name": "a.pdf",
            "mime_type": "application/pdf",
            "size_bytes": 11 * 1024 * 1024,
        },
    )
    assert too_big.status_code == 422 and too_big.json()["code"] == "file_size"

    fake_pdf = await upload(client, drive, "trade_licence", b"MZ not a pdf at all")
    assert (
        fake_pdf["response"].status_code == 422
        and fake_pdf["response"].json()["code"] == "file_type"
    )

    first = await upload(client, drive, "trade_licence", PDF)
    assert first["response"].status_code == 200
    second = await upload(client, drive, "trade_licence", PDF + b"v2")  # replace before submitting
    docs = second["response"].json()["documents"]
    assert [d["id"] for d in docs if d["kind"] == "trade_licence"] == [second["document_id"]]

    # Folders: <Root>/<code> - <name>/ with KYC, Agreements, Clients.
    names = {name for name, _ in drive.folders.values()}
    assert {"KYC", "Agreements", "Clients"} <= names
    assert any(n.startswith("P-") and n.endswith("Acme Advisory LLC") for n in names)

    # The same Drive file can't be claimed twice.
    reuse = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": "signatory_id",
            "file_name": "b.pdf",
            "mime_type": "application/pdf",
            "size_bytes": len(PDF),
        },
    )
    claim = await client.post(
        f"/api/v1/partner/uploads/{reuse.json()['document_id']}/complete",
        json={"drive_file_id": first["file_id"]},
    )
    assert claim.status_code == 422

    not_ready = await client.post(
        "/api/v1/partner/application/agreements", json={"declaration": True}
    )
    assert not_ready.status_code == 422 and not_ready.json()["code"] == "application_incomplete"
    no_declaration = await client.post(
        "/api/v1/partner/application/agreements", json={"declaration": False}
    )
    assert no_declaration.status_code == 422

    file = await client.get(f"/api/v1/partner/documents/{second['document_id']}/file")
    assert file.status_code == 200 and file.content == PDF + b"v2"


async def test_full_onboarding_review_and_countersign(client, fakes, programmes, make_user):
    drive, email = fakes
    admin = await make_user("administrator")
    pm = await make_user("partnerships_manager")
    agent = await make_user("agent")

    # Standard rate for programme 1; programme 2 has none ("To be agreed").
    await staff_sign_in(client, admin)
    rate = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={
            "program_id": programmes[0],
            "engagement_type": "b2b_collaborator",
            "rate_type": "percent",
            "rate_value": "12.5",
            "notes": "Payable on approval",
        },
    )
    assert rate.status_code == 200, rate.text

    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes, both=True)
    generated = await client.post(
        "/api/v1/partner/application/agreements", json={"declaration": True}
    )
    assert generated.status_code == 200, generated.text
    app = generated.json()
    assert app["status"] == "pending_signature"
    collab, agent_eng = app["engagements"]
    assert (
        collab["engagement_type"] == "b2b_collaborator"
        and agent_eng["engagement_type"] == "submission_agent"
    )
    reference = collab["agreement"]["reference"]
    assert (
        re.fullmatch(r"TEG-B2B-\d{4}-\d{4}", reference)
        and agent_eng["agreement"]["reference"] != reference
    )
    rows = {c["program_name"]: c for c in collab["agreement"]["commissions"]}
    assert (
        rows["Zeta Golden Visa 1"]["rate_type"] == "percent"
        and rows["Zeta Golden Visa 1"]["rate_value"] == "12.50"
    )
    assert rows["Zeta Golden Visa 2"]["rate_type"] is None
    pdf = await client.get(
        f"/api/v1/partner/documents/{collab['agreement']['generated_doc_id']}/file"
    )
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    # Generating again does nothing new; submitting without signed copies is refused.
    again = await client.post("/api/v1/partner/application/agreements", json={"declaration": True})
    assert again.json()["engagements"][0]["agreement"]["id"] == collab["agreement"]["id"]
    early = await client.post("/api/v1/partner/application/submit", json={})
    assert early.status_code == 422 and early.json()["code"] == "signed_copy_missing"

    # Changing details replaces the unsigned agreement (same reference, version 2).
    changed = await client.put("/api/v1/partner/application", json={"signatory_name": "Samira Lee"})
    assert (
        changed.json()["status"] == "draft"
        and changed.json()["engagements"][0]["agreement"] is None
    )
    submitted = await generate_and_submit(client, drive)
    assert submitted["status"] == "under_review" and not submitted["editable"]
    collab = submitted["engagements"][0]
    assert collab["agreement"]["reference"] == reference and collab["agreement"]["version"] == 2
    locked = await client.put("/api/v1/partner/application", json={"legal_name": "Other"})
    assert locked.status_code == 409

    # Staff: only B2B roles see the queue.
    await staff_sign_in(client, agent)
    assert (await client.get("/api/v1/b2b/applications")).status_code == 403
    await staff_sign_in(client, pm)
    queue = (await client.get("/api/v1/b2b/applications")).json()
    mine = [r for r in queue if r["reference"] == reference]
    assert mine and mine[0]["status"] == "under_review"
    partner_id = mine[0]["partner_id"]
    assert (
        await client.put(
            "/api/v1/settings/b2b-commissions",
            json={
                "program_id": programmes[0],
                "engagement_type": "b2b_collaborator",
                "rate_type": None,
            },
        )
    ).status_code == 403  # PM can view rates, not change them

    profile = (await client.get(f"/api/v1/b2b/partners/{partner_id}")).json()
    assert (
        profile["legal_name"] == "Acme Advisory LLC"
        and len(profile["engagements"][0]["history"]) == 1
    )
    kyc = next(d for d in profile["documents"] if d["kind"] == "trade_licence")
    download = await client.get(f"/api/v1/b2b/documents/{kyc['id']}/file")
    assert download.status_code == 200 and download.content == PDF

    # Request changes -> partner fixes (new signed copy) -> resubmits.
    sent_back = await client.post(
        f"/api/v1/b2b/agreements/{collab['agreement']['id']}/request-changes",
        json={"reason": "The signature page is missing."},
    )
    assert sent_back.status_code == 204, sent_back.text
    assert email.sent[-1].subject == "TEG has asked for changes to your application"
    assert "signature page is missing" in email.sent[-1].text

    client.cookies.clear()
    login = await client.post(
        "/api/v1/partner/auth/login", json={"email": email.sent[0].to, "password": PARTNER_PASSWORD}
    )
    assert login.status_code == 200
    app = (await client.get("/api/v1/partner/application")).json()
    assert (
        app["status"] == "changes_requested" and app["engagements"][0]["agreement"]["review_note"]
    )
    resigned = await upload(
        client, drive, "agreement_signed", PDF + b"fixed", agreement_id=collab["agreement"]["id"]
    )
    assert resigned["response"].status_code == 200
    assert (await client.post("/api/v1/partner/application/submit", json={})).json()[
        "status"
    ] == "under_review"

    # Approve, then countersign -> Active.
    await staff_sign_in(client, pm)
    agreement_id = collab["agreement"]["id"]
    early_cs = await client.post(
        f"/api/v1/b2b/agreements/{agreement_id}/countersign-upload",
        json={"file_name": "cs.pdf", "mime_type": "application/pdf", "size_bytes": len(PDF)},
    )
    assert early_cs.status_code == 409
    assert (
        await client.post(f"/api/v1/b2b/agreements/{agreement_id}/approve", json={"note": "OK"})
    ).status_code == 204
    ticket = (
        await client.post(
            f"/api/v1/b2b/agreements/{agreement_id}/countersign-upload",
            json={"file_name": "cs.pdf", "mime_type": "application/pdf", "size_bytes": len(PDF)},
        )
    ).json()
    file = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], PDF)
    done = await client.post(
        f"/api/v1/b2b/agreements/{agreement_id}/countersigned",
        json={"document_id": ticket["document_id"], "drive_file_id": file.id},
    )
    assert done.status_code == 204, done.text
    assert email.sent[-1].subject == "Your TEG partnership is active"
    issued = (await client.get(f"/api/v1/b2b/partners/{partner_id}")).json()["referral_code"]
    assert issued == "ACM01"  # issued on approval, from "Acme Advisory LLC"

    profile = (await client.get(f"/api/v1/b2b/partners/{partner_id}")).json()
    assert profile["status"] == "active" and profile["approved_at"]
    assert profile["engagements"][0]["status"] == "active"
    assert (
        profile["engagements"][1]["status"] == "under_review"
    )  # the other agreement is reviewed on its own

    # Suspend needs a reason; reactivate returns to active.
    assert (
        await client.post(f"/api/v1/b2b/partners/{partner_id}/suspend", json={})
    ).status_code == 422
    suspended = await client.post(
        f"/api/v1/b2b/partners/{partner_id}/suspend", json={"note": "Compliance check"}
    )
    assert suspended.json()["status"] == "suspended"
    assert (await client.post(f"/api/v1/b2b/partners/{partner_id}/activate", json={})).json()[
        "status"
    ] == "active"

    # Reject the second agreement; the partner stays active through the first.
    second = profile["engagements"][1]["agreement"]["id"]
    assert (
        await client.post(f"/api/v1/b2b/agreements/{second}/reject", json={"reason": "Not offered"})
    ).status_code == 204
    assert (await client.get(f"/api/v1/b2b/partners/{partner_id}")).json()["status"] == "active"


async def test_partners_cannot_reach_each_other(client, fakes, programmes):
    drive, email = fakes
    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes)
    a = (
        await client.post("/api/v1/partner/application/agreements", json={"declaration": True})
    ).json()
    a_agreement = a["engagements"][0]["agreement"]
    a_doc = a["documents"][0]["id"]

    await new_partner(client, email)  # partner B
    assert (await client.get(f"/api/v1/partner/documents/{a_doc}/file")).status_code == 404
    assert (
        await client.get(f"/api/v1/partner/documents/{a_agreement['generated_doc_id']}/file")
    ).status_code == 404
    steal = await client.post(
        "/api/v1/partner/uploads",
        json={
            "kind": "agreement_signed",
            "file_name": "x.pdf",
            "mime_type": "application/pdf",
            "size_bytes": 10,
            "agreement_id": a_agreement["id"],
        },
    )
    assert steal.status_code == 404
    hijack = await client.post(
        f"/api/v1/partner/uploads/{a_doc}/complete", json={"drive_file_id": "file-x"}
    )
    assert hijack.status_code == 404
    b = (await client.get("/api/v1/partner/application")).json()
    assert b["engagements"] == [] and b["documents"] == [] and b["code"] != a["code"]
    # Partner cookies never open staff pages.
    assert (await client.get(f"/api/v1/b2b/documents/{a_doc}/file")).status_code == 401


async def test_templates_rates_and_settings(client, fakes, programmes, make_user):
    drive, _email = fakes
    admin = await make_user("administrator")
    pm = await make_user("partnerships_manager")
    await staff_sign_in(client, admin)

    templates = (await client.get("/api/v1/settings/b2b-templates")).json()
    active = {t["engagement_type"]: t for t in templates if t["is_active"]}
    assert set(active) == {"b2b_collaborator", "submission_agent"}
    preview = await client.get(
        f"/api/v1/settings/b2b-templates/{active['b2b_collaborator']['id']}/preview?partner_type=individual"
    )
    assert preview.status_code == 200 and preview.content.startswith(b"%PDF")
    new = await client.post(
        "/api/v1/settings/b2b-templates",
        json={
            "engagement_type": "b2b_collaborator",
            "title": "B2B Collaborator Agreement",
            "clauses": [
                {"heading": "Parties", "applies": "company", "text": "TEG and {legal_name}."},
                {"heading": "Term", "text": "One year."},
            ],
        },
    )
    assert (
        new.status_code == 200
        and new.json()["version"] == active["b2b_collaborator"]["version"] + 1
    )
    after = (await client.get("/api/v1/settings/b2b-templates")).json()
    assert [
        t["version"] for t in after if t["engagement_type"] == "b2b_collaborator" and t["is_active"]
    ] == [new.json()["version"]]

    fixed_no_currency = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={
            "program_id": programmes[0],
            "engagement_type": "submission_agent",
            "rate_type": "fixed",
            "rate_value": "1500",
        },
    )
    assert fixed_no_currency.status_code == 422
    fixed = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={
            "program_id": programmes[0],
            "engagement_type": "submission_agent",
            "rate_type": "fixed",
            "rate_value": "1500",
            "currency": "usd",
        },
    )
    rates = [r for r in fixed.json()["rates"] if r["program_id"] == programmes[0]]
    assert rates[0]["currency"] == "USD"
    cleared = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={
            "program_id": programmes[0],
            "engagement_type": "submission_agent",
            "rate_type": None,
        },
    )
    assert not [r for r in cleared.json()["rates"] if r["program_id"] == programmes[0]]

    settings = await client.patch("/api/v1/settings/b2b", json={"protection_months": 18})
    assert settings.status_code == 200 and settings.json()["protection_months"] == 18
    assert settings.json()["max_file_mb"] == 10
    check = await client.post("/api/v1/settings/b2b/connection-check", json={})
    assert check.status_code == 200 and check.json()["drive_ok"] is True

    await staff_sign_in(client, pm)
    assert (await client.get("/api/v1/settings/b2b-commissions")).status_code == 200
    assert (await client.get("/api/v1/settings/b2b-templates")).status_code == 403
    assert (await client.get("/api/v1/settings/b2b")).status_code == 403


async def test_drive_setup_problem_is_a_clear_error_not_a_crash(
    client, fakes, programmes, make_user
):
    """Live bug 7 Dec 2026: an unreadable or missing Drive key crashed uploads with a 500."""
    from app.core.config import get_settings
    from app.integrations import drive as drive_module

    _drive, email = fakes
    await new_partner(client, email)
    saved = await client.put(
        "/api/v1/partner/application",
        json={**COMPANY, "engagements": {"b2b_collaborator": programmes}},
    )
    assert saved.status_code == 200

    config = get_settings()
    saved_env = (
        config.app_env,
        config.google_service_account_json,
        config.b2b_drive_root_folder_id,
    )
    try:
        config.app_env, config.b2b_drive_root_folder_id = "production", "root-folder"
        for key in (None, '{"client_email": "x@y", "private_key": "not a key"}'):
            config.google_service_account_json = key
            drive_module.use_drive(None)
            ticket = await client.post(
                "/api/v1/partner/uploads",
                json={"kind": "trade_licence", "file_name": "a.pdf",
                      "mime_type": "application/pdf", "size_bytes": 100},
            )  # fmt: skip
            assert ticket.status_code == 503, ticket.text
            assert ticket.json()["code"] == "drive_not_configured"
            # Setup details stay out of the partner's view.
            assert "GOOGLE" not in ticket.json()["detail"]

        # Back to local: secure cookies would not travel over the http test client.
        config.app_env = saved_env[0]
        drive_module.use_drive(None)
        admin = await make_user("administrator")
        await staff_sign_in(client, admin)
        response = await client.post("/api/v1/settings/b2b/connection-check", json={})
        check = response.json()
        assert check["drive_ok"] is False and "private_key can't be read" in check["drive_detail"]
    finally:
        config.app_env, config.google_service_account_json, config.b2b_drive_root_folder_id = (
            saved_env
        )
        drive_module.use_drive(None)


async def test_programmes_not_offered_to_partners_are_hidden(client, fakes, programmes, make_user):
    """Programmes switched off for partners stay in the CRM but not in the portal (8 Dec 2026)."""
    _drive, email = fakes
    admin = await make_user("administrator")
    await staff_sign_in(client, admin)
    withdrawn = await client.patch(
        f"/api/v1/settings/programs/{programmes[1]}", json={"offered_to_partners": False}
    )
    assert withdrawn.status_code == 200 and withdrawn.json()["offered_to_partners"] is False
    rate_programmes = (await client.get("/api/v1/settings/b2b-commissions")).json()["programmes"]
    assert programmes[0] in {p["id"] for p in rate_programmes}
    assert programmes[1] not in {p["id"] for p in rate_programmes}
    all_programmes = (await client.get("/api/v1/settings/programs")).json()
    assert programmes[1] in {p["id"] for p in all_programmes}  # still in the CRM
    codes = {p["code"] for p in all_programmes if p["offered_to_partners"]}
    assert {"PT_GV", "AE_GV", "AU_SKILLED"} <= codes  # added by migration 0013
    assert not {"CA_SUV", "CBI_RBI", "UK_INNOVATOR"} & codes

    await new_partner(client, email)
    offered = {
        p["id"] for p in (await client.get("/api/v1/partner/application")).json()["programmes"]
    }
    assert programmes[0] in offered and programmes[1] not in offered
    refused = await client.put(
        "/api/v1/partner/application", json={"engagements": {"b2b_collaborator": [programmes[1]]}}
    )
    assert refused.status_code == 422 and refused.json()["code"] == "invalid_programme"


async def test_teg_templates_are_used_for_new_agreements(client, fakes, programmes, make_user):
    """TEG's own wording (migration 0016) is the active version of both templates."""
    drive, email = fakes
    admin = await make_user("administrator")
    await staff_sign_in(client, admin)
    templates = (await client.get("/api/v1/settings/b2b-templates")).json()
    active = {t["engagement_type"]: t for t in templates if t["is_active"]}
    assert active["b2b_collaborator"]["title"] == "B2B COLLABORATOR AGREEMENT"
    assert active["submission_agent"]["title"] == "SUBMISSION AGENT AGREEMENT"
    headings = [c["heading"] for c in active["submission_agent"]["clauses"]]
    assert (
        "10. GOVERNING LAW AND DISPUTE RESOLUTION" in headings
        and "2.3 Client Contact Restriction" in headings
    )
    applies = {c["applies"] for c in active["b2b_collaborator"]["clauses"]}
    assert applies == {"always", "company", "individual"}
    for partner_type in ("company", "individual"):
        preview = await client.get(
            f"/api/v1/settings/b2b-templates/{active['submission_agent']['id']}/preview",
            params={"partner_type": partner_type},
        )
        assert preview.status_code == 200 and preview.content.startswith(b"%PDF")

    # A partner's agreement is generated from it, with their name and address filled in.
    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes, both=True)
    generated = await client.post(
        "/api/v1/partner/application/agreements", json={"declaration": True}
    )
    assert generated.status_code == 200, generated.text
    for engagement in generated.json()["engagements"]:
        doc = engagement["agreement"]["generated_doc_id"]
        pdf = await client.get(f"/api/v1/partner/documents/{doc}/file")
        assert pdf.status_code == 200 and len(pdf.content) > 8000


async def test_termination_closes_unsigned_agreements(client, fakes, programmes, make_user):
    drive, email = fakes
    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes)
    generated = (
        await client.post("/api/v1/partner/application/agreements", json={"declaration": True})
    ).json()
    agreement_id = generated["engagements"][0]["agreement"]["id"]

    await staff_sign_in(client, await make_user("super_admin"))
    partner_id = (
        await client.get("/api/v1/b2b/partners", params={"status": "pending_signature"})
    ).json()
    partner_id = next(
        p["id"] for p in partner_id["items"] if p["legal_name"] == "Acme Advisory LLC"
    )
    done = await client.post(
        f"/api/v1/b2b/partners/{partner_id}/terminate",
        json={"note": "Not proceeding", "clients": "keep"},
    )
    assert done.status_code == 200, done.text
    engagement = done.json()["engagements"][0]
    assert (
        engagement["status"] == "terminated" and engagement["agreement"]["status"] == "terminated"
    )

    client.cookies.clear()
    login = await client.post(
        "/api/v1/partner/auth/login", json={"email": email.sent[0].to, "password": PARTNER_PASSWORD}
    )
    assert login.status_code == 200
    late = await client.post("/api/v1/partner/uploads", json={
        "kind": "agreement_signed", "file_name": "s.pdf", "mime_type": "application/pdf",
        "size_bytes": 100, "agreement_id": agreement_id,
    })  # fmt: skip
    assert late.status_code == 409


async def test_commission_and_professional_fee_in_annex(client, fakes, programmes, make_user):
    """Each programme and engagement has a commission and a professional/processing fee."""
    drive, email = fakes
    await staff_sign_in(client, await make_user("administrator"))
    base = {"program_id": programmes[0], "engagement_type": "b2b_collaborator"}
    commission = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={**base, "component": "commission", "rate_type": "percent", "rate_value": "10"},
    )
    assert commission.status_code == 200, commission.text
    fee = await client.put(
        "/api/v1/settings/b2b-commissions",
        json={**base, "component": "professional_fee", "rate_type": "fixed", "rate_value": "2000",
              "currency": "USD", "notes": "Payable at signing"},
    )  # fmt: skip
    rates = [r for r in fee.json()["rates"] if r["program_id"] == programmes[0]]
    assert {(r["component"], r["rate_type"]) for r in rates} == {
        ("commission", "percent"),
        ("professional_fee", "fixed"),
    }

    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes)
    generated = (
        await client.post("/api/v1/partner/application/agreements", json={"declaration": True})
    ).json()
    rows = {c["program_name"]: c for c in generated["engagements"][0]["agreement"]["commissions"]}
    first = rows["Zeta Golden Visa 1"]
    assert first["rate_type"] == "percent" and first["rate_value"] == "10.00"
    assert first["fee_rate_type"] == "fixed" and first["fee_rate_value"] == "2000.00"
    assert first["fee_currency"] == "USD" and first["fee_notes"] == "Payable at signing"
    second = rows["Zeta Golden Visa 2"]
    assert second["rate_type"] is None and second["fee_rate_type"] is None  # to be agreed


async def test_no_commission_is_separate_from_to_be_agreed(client, fakes, programmes, make_user):
    """'No commission' is a decision; 'to be agreed' means no rate yet (9 Dec 2026)."""
    from app.services.agreement_pdf import AnnexRow

    drive, email = fakes
    await staff_sign_in(client, await make_user("administrator"))
    put = "/api/v1/settings/b2b-commissions"
    base = {"engagement_type": "b2b_collaborator", "component": "commission"}
    none = await client.put(put, json={**base, "program_id": programmes[0], "rate_type": "none"})
    assert none.status_code == 200, none.text
    row = next(r for r in none.json()["rates"] if r["program_id"] == programmes[0])
    assert row["rate_type"] == "none" and row["currency"] is None
    await client.put(
        put, json={**base, "program_id": programmes[1], "rate_type": "percent", "rate_value": "8"}
    )
    cleared = await client.put(put, json={**base, "program_id": programmes[1], "rate_type": "tba"})
    assert not [r for r in cleared.json()["rates"] if r["program_id"] == programmes[1]]

    await new_partner(client, email)
    await ready_to_generate(client, drive, programmes)
    generated = (
        await client.post("/api/v1/partner/application/agreements", json={"declaration": True})
    ).json()
    rows = {c["program_name"]: c for c in generated["engagements"][0]["agreement"]["commissions"]}
    assert rows["Zeta Golden Visa 1"]["rate_type"] == "none"
    assert rows["Zeta Golden Visa 2"]["rate_type"] is None
    assert AnnexRow("x", "none", None, None, None).rate_text == "No commission"
    assert AnnexRow("x", None, None, None, None, fee_rate_type="none").fee_text == "No fee"
    assert AnnexRow("x", "tba", None, None, None).rate_text == "To be agreed"
