"""Processing P6: KYC/AML records, the compliance gate, hold, pack and client consent."""

from datetime import date, timedelta

import pytest

from app.models.processing import KycRecord
from app.services.processing_kyc import is_adult, missing_of, today
from tests.test_processing_p1_api import sign_in
from tests.test_processing_p3_api import drive as drive  # noqa: F401 - fixture
from tests.test_processing_p3_api import open_file, programme

FULL = {
    "pep": "clear",
    "sanctions": "clear",
    "adverse_media": "skipped",
    "adverse_media_notes": "No reliable source for this name",
    "screened_with": "World-Check",
    "source_of_funds": "Sale of a property in Lahore, 2025",
    "source_of_wealth": "Business owner for 20 years",
    "risk_rating": "low",
}


def person(tab: dict, relationship: str) -> dict:
    return next(a for a in tab["applicants"] if a["relationship"] == relationship)


async def put(client, file_id: str, applicant_id: str, **body):
    return await client.put(f"/api/v1/processing/files/{file_id}/kyc/{applicant_id}", json=body)


async def status(client, file_id: str, to: str, reason: str | None = None):
    body = {"status": to, **({"reason": reason} if reason else {})}
    return await client.post(f"/api/v1/processing/files/{file_id}/status", json=body)


def test_adults_and_what_is_missing():
    on = date(2026, 12, 21)
    assert is_adult(None, on) is True
    assert is_adult(date(2008, 12, 21), on) is True
    assert is_adult(date(2008, 12, 22), on) is False
    record = KycRecord(pep="skipped", sanctions="match", adverse_media=None)
    assert missing_of(record) == [
        "Why the pep check was skipped",
        "Notes on the sanctions screening match",
        "Adverse media result",
        "Source of funds",
        "Source of wealth",
        "Risk rating",
        "Who checked",
        "Date checked",
    ]


@pytest.mark.anyio
@pytest.mark.live_db
async def test_kyc_records_gate_hold_pack_and_consent(client, make_user, drive):  # noqa: F811
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    officer = await make_user("compliance_officer")
    administrator = await make_user("administrator")
    finance = await make_user("finance")
    await sign_in(client, admin)
    prog = await programme(client)
    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    fid = file["id"]
    base = f"/api/v1/processing/files/{fid}"
    for body in (
        {"full_name": "Sara Client", "relationship": "spouse", "date_of_birth": "1985-03-01"},
        {"full_name": "Ali Client", "relationship": "child",
         "date_of_birth": (today() - timedelta(days=365 * 10)).isoformat()},
    ):  # fmt: skip
        added = await client.post(f"{base}/applicants", json=body)
        assert added.status_code == 201, added.text

    # Everyone who opens the file sees the counts; the main applicant and spouse need KYC.
    await sign_in(client, manager)
    detail = (await client.get(base)).json()
    assert detail["allowed"]["kyc"] is True
    assert (detail["kyc"]["required"], detail["kyc"]["approved"]) == (2, 0)
    assert "on_hold_compliance" in detail["allowed"]["statuses"]
    tab = (await client.get(f"{base}/kyc")).json()
    child = person(tab, "child")
    assert (child["adult"], child["required"], child["state"]) == (False, False, "missing")
    main, spouse = person(tab, "main"), person(tab, "spouse")
    assert main["state"] == "missing" and tab["allowed"]["approve"] is False

    # No Submitted until every adult's record is approved (PR-K2).
    await sign_in(client, head)
    blocked = await status(client, fid, "submitted")
    assert blocked.status_code == 422 and blocked.json()["code"] == "kyc_gate", blocked.text
    assert "KYC not started" in blocked.json()["detail"]

    # The case manager fills in the main applicant's record and sends it.
    await sign_in(client, manager)
    saved = await put(client, fid, main["applicant_id"], pep="clear")
    assert saved.status_code == 200, saved.text
    record = person(saved.json(), "main")["record"]
    early = await client.post(f"/api/v1/processing/kyc/{record['id']}/submit", json={})
    assert early.status_code == 422 and early.json()["code"] == "kyc_incomplete"
    assert "Source of funds" in early.json()["detail"]
    saved = await put(
        client,
        fid,
        main["applicant_id"],
        **FULL,
        checked_by_user_id=str(manager.id),
        checked_on=today().isoformat(),
    )
    record = person(saved.json(), "main")["record"]
    assert record["missing"] == [] and record["skipped"] == ["Adverse media"]
    sent = await client.post(f"/api/v1/processing/kyc/{record['id']}/submit", json={})
    assert person(sent.json(), "main")["state"] == "review", sent.text
    mine = await client.post(f"/api/v1/processing/kyc/{record['id']}/approve", json={})
    assert mine.status_code == 403

    # The spouse is high risk: the Compliance Officer, then a Super Admin.
    saved = await put(
        client,
        fid,
        spouse["applicant_id"],
        **{**FULL, "risk_rating": "high", "pep": "match", "pep_notes": "Former minister"},
        checked_by_user_id=str(manager.id),
        checked_on=today().isoformat(),
    )
    high = person(saved.json(), "spouse")["record"]
    await client.post(f"/api/v1/processing/kyc/{high['id']}/submit", json={})

    await sign_in(client, officer)
    bell = [i["title"] for i in (await client.get("/api/v1/notifications")).json()["items"]]
    assert "KYC to approve: Sara Client" in bell
    ok = await client.post(f"/api/v1/processing/kyc/{record['id']}/approve", json={})
    assert person(ok.json(), "main")["state"] == "approved", ok.text
    ok = await client.post(f"/api/v1/processing/kyc/{high['id']}/approve", json={})
    assert person(ok.json(), "spouse")["state"] == "director"
    again = await client.post(f"/api/v1/processing/kyc/{high['id']}/approve", json={})
    assert again.status_code == 403
    queue = (await client.get("/api/v1/processing/kyc")).json()
    waiting = [i for i in queue["items"] if i["file_id"] == fid]
    assert [(i["applicant_name"], i["state"]) for i in waiting] == [("Sara Client", "director")]

    await sign_in(client, admin)
    bell = [i["title"] for i in (await client.get("/api/v1/notifications")).json()["items"]]
    assert "High-risk applicant to approve: Sara Client" in bell
    ok = await client.post(f"/api/v1/processing/kyc/{high['id']}/approve", json={})
    assert person(ok.json(), "spouse")["state"] == "approved"
    assert person(ok.json(), "spouse")["record"]["director_by"]["id"] == str(admin.id)

    # Changing an approved record sends it back; the officer returns it once.
    await sign_in(client, manager)
    changed = await put(
        client,
        fid,
        main["applicant_id"],
        **{**FULL, "source_of_funds": "Sale of two properties"},
        checked_by_user_id=str(manager.id),
        checked_on=today().isoformat(),
    )
    assert person(changed.json(), "main")["state"] == "open"
    assert changed.json()["blockers"] == [f"{file['client_name']}: KYC not sent for approval"]
    await client.post(f"/api/v1/processing/kyc/{record['id']}/submit", json={})
    await sign_in(client, officer)
    empty = await client.post(f"/api/v1/processing/kyc/{record['id']}/return", json={"reason": " "})
    assert empty.status_code == 422
    back = await client.post(
        f"/api/v1/processing/kyc/{record['id']}/return", json={"reason": "Add the sale date"}
    )
    assert person(back.json(), "main")["record"]["returned_reason"] == "Add the sale date"
    await sign_in(client, manager)
    bell = [i["title"] for i in (await client.get("/api/v1/notifications")).json()["items"]]
    assert f"KYC returned to you: {file['client_name']}" in bell
    await client.post(f"/api/v1/processing/kyc/{record['id']}/submit", json={})
    await sign_in(client, officer)
    await client.post(f"/api/v1/processing/kyc/{record['id']}/approve", json={})

    # Evidence: uploaded to Drive, served through the CRM.
    await sign_in(client, manager)
    data = b"%PDF-1.4 screening result"
    started = await client.post(
        f"/api/v1/processing/kyc/{record['id']}/evidence/uploads",
        json={"file_name": "world-check.pdf", "mime_type": "application/pdf",
              "size_bytes": len(data)},
    )  # fmt: skip
    assert started.status_code == 200, started.text
    ticket = started.json()
    stored = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], data)
    done = await client.post(
        "/api/v1/processing/kyc-evidence/uploads/complete",
        json={"evidence_id": ticket["evidence_id"], "drive_file_id": stored.id},
    )
    evidence = person(done.json(), "main")["record"]["evidence"]
    assert [e["file_name"] for e in evidence] == ["world-check.pdf"], done.text
    assert person(done.json(), "main")["state"] == "approved"  # evidence doesn't reopen
    got = await client.get(f"/api/v1/processing/kyc-evidence/{evidence[0]['id']}/file")
    assert got.content == data and got.headers["X-Parts"] == "1"

    # Now Submitted is allowed.
    await sign_in(client, head)
    moved = await status(client, fid, "submitted")
    assert moved.status_code == 200, moved.text

    # Only Compliance holds and releases; the officer can do it without file edit rights.
    await sign_in(client, administrator)
    detail = (await client.get(base)).json()
    assert "on_hold_compliance" not in detail["allowed"]["statuses"]
    assert detail["allowed"]["kyc"] is True  # sees the KYC tab, can't change it
    await sign_in(client, finance)
    detail = (await client.get(base)).json()
    assert detail["allowed"]["kyc"] is False and detail["kyc"]["required"] == 2
    assert (await client.get(f"{base}/kyc")).status_code == 403
    await sign_in(client, officer)
    detail = (await client.get(base)).json()
    assert detail["allowed"]["statuses"] == ["on_hold_compliance"]
    held = await status(client, fid, "on_hold_compliance", "Source of funds query")
    assert held.status_code == 200 and held.json()["status"] == "on_hold_compliance", held.text
    queue = (await client.get("/api/v1/processing/kyc")).json()
    hold = next(h for h in queue["holds"] if h["file_id"] == fid)
    assert hold["reason"] == "Source of funds query"
    await sign_in(client, administrator)
    assert "active" not in (await client.get(base)).json()["allowed"]["statuses"]
    stuck = await status(client, fid, "active")
    assert stuck.status_code == 403
    await sign_in(client, officer)
    assert (await status(client, fid, "active")).status_code == 200

    # Compliance pack: the officer exports it (logged); a case manager can't.
    await sign_in(client, manager)
    assert (await client.get(f"{base}/compliance-pack")).status_code == 403
    await sign_in(client, officer)
    pack = await client.get(f"{base}/compliance-pack")
    assert pack.status_code == 200, pack.text
    paths = [i["path"] for i in pack.json()["items"]]
    assert f"KYC evidence/{file['client_name']}/world-check.pdf" in paths
    index = await client.get(pack.json()["index_url"])
    assert index.status_code == 200 and index.content.startswith(b"%PDF"), index.text
    await sign_in(client, admin)
    audit = await client.get(
        "/api/v1/audit-logs", params={"entity_type": "processing_file", "entity_id": fid}
    )
    assert "compliance_pack_exported" in [r["action"] for r in audit.json()["items"]], audit.text

    # Consent: only against a published form; recorded on the client's contact.
    await sign_in(client, manager)
    detail = (await client.get(base)).json()
    assert detail["kyc"]["consent"] is None
    printed = await client.get(f"{base}/consent-form.pdf")
    assert printed.status_code == 200 and printed.content.startswith(b"%PDF")
    await sign_in(client, admin)
    forms = (await client.get("/api/v1/settings/consent-forms")).json()
    if forms["forms"][0]["published_at"] is None:
        draft = forms["forms"][0]["version"]
        unpublished = await client.post(
            f"{base}/consent",
            json={"on": today().isoformat(), "version": draft, "method": "signed_form"},
        )
        assert unpublished.status_code == 422 and unpublished.json()["code"] == "consent_form"
    else:
        saved = await client.put(
            "/api/v1/settings/consent-forms/draft",
            json={"title": "Consent", "body": "1. Test\nText"},
        )
        assert saved.json()["forms"][0]["published_at"] is None
    published = await client.post("/api/v1/settings/consent-forms/draft/publish", json={})
    assert published.status_code == 200, published.text
    version = published.json()["forms"][0]["version"]
    again = await client.post("/api/v1/settings/consent-forms/draft/publish", json={})
    assert again.json()["code"] == "no_draft"
    await sign_in(client, manager)
    assert (await client.get(base)).json()["kyc"]["consent_form_version"] == version
    future = await client.post(
        f"{base}/consent",
        json={"on": (today() + timedelta(days=1)).isoformat(), "version": version,
              "method": "signed_form"},
    )  # fmt: skip
    assert future.status_code == 422
    recorded = await client.post(
        f"{base}/consent",
        json={"on": today().isoformat(), "version": version, "method": "signed_form"},
    )
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["consent"]["version"] == version
    assert recorded.json()["consent"]["recorded_by"]["id"] == str(manager.id)
    withdrawn = await client.post(f"{base}/consent/withdraw", json={"reason": "Client asked"})
    assert withdrawn.json()["consent"] is None
