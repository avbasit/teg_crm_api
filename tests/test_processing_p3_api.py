"""Processing P3: document checklists, documents per applicant, uploads, verification, gate."""

import uuid
from datetime import date, timedelta

import pytest

from app.core.dates import add_months
from app.services import processing_rules
from app.services.intake_service import now_utc
from tests.test_processing_p1_api import make_lead, sign_in, won_status

STAGES = [
    {"name": "Onboarding"},
    {"name": "Documents"},
    {"name": "File for submission"},
    {"name": "Approved"},
]
CHECKLIST = [
    {"name": "Passport", "applies_to": "everyone", "is_passport": True},
    {"name": "Bank statement", "applies_to": "main", "validity_count": 3,
     "validity_unit": "months", "notes": "Last 6 months, stamped by the bank"},
    {"name": "Marriage certificate", "applies_to": "spouse", "needs_apostille": True,
     "needs_translation": True},
    {"name": "Birth certificate", "applies_to": "children", "needs_certified": True},
    {"name": "Police certificate", "applies_to": "adult_dependants", "validity_count": 6,
     "validity_unit": "months"},
    {"name": "CV", "applies_to": "main", "is_required": False},
    {"name": "Investment form", "applies_to": "file"},
]  # fmt: skip


@pytest.fixture
def drive():
    """A fake Google Drive for the test."""
    from app.integrations import drive as drive_module

    fake = drive_module.FakeDrive()
    drive_module.use_drive(fake)
    yield fake
    drive_module.use_drive(None)


async def programme(client, *, gate: bool = False, months: int | None = 6) -> dict:
    code = f"P3_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs",
        json={
            "code": code,
            "name": f"Test {code}",
            "category": "cbi",
            "min_passport_validity_months": months,
        },
    )
    assert made.status_code == 201, made.text
    prog = made.json()
    stages = [dict(s) for s in STAGES]
    stages[2]["documents_verified"] = gate
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{prog['id']}", json={"stages": stages}
    )
    assert saved.status_code == 200, saved.text
    return prog


async def save_checklist(client, program_id: str, items: list[dict]) -> dict:
    saved = await client.put(
        f"/api/v1/settings/document-checklists/{program_id}", json={"items": items}
    )
    assert saved.status_code == 200, saved.text
    return saved.json()


async def open_file(client, program_id: str, **body) -> dict:
    lead = await make_lead(client, program_id, won=await won_status(client))
    opened = await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json=body)
    assert opened.status_code == 201, opened.text
    return opened.json()


async def docs(client, file_id: str) -> dict:
    got = await client.get(f"/api/v1/processing/files/{file_id}/documents")
    assert got.status_code == 200, got.text
    return got.json()


def names(group: dict) -> list[str]:
    return [d["name"] for d in group["documents"]]


def find(tab: dict, name: str, who: str | None = "main") -> dict:
    for group in tab["groups"]:
        owner = group["applicant"]["relationship"] if group["applicant"] else None
        if owner == who:
            return next(d for d in group["documents"] if d["name"] == name)
    raise AssertionError(f"{name} for {who} not found")


async def upload(client, drive, document_id: str, data: bytes, name: str = "scan.pdf") -> dict:
    started = await client.post(
        f"/api/v1/processing/documents/{document_id}/uploads",
        json={"file_name": name, "mime_type": "application/pdf", "size_bytes": len(data)},
    )
    assert started.status_code == 200, started.text
    ticket = started.json()
    assert ticket["upload_url"].startswith("/api/v1/partner/dev-drive/")
    stored = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], data)
    done = await client.post(
        "/api/v1/processing/documents/uploads/complete",
        json={"version_id": ticket["version_id"], "drive_file_id": stored.id},
    )
    assert done.status_code == 200, done.text
    return done.json()


async def patch(client, document_id: str, **body):
    return await client.patch(f"/api/v1/processing/documents/{document_id}", json=body)


@pytest.mark.anyio
@pytest.mark.live_db
async def test_checklist_settings_and_copies_per_applicant(client, make_user):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    await sign_in(client, admin)
    prog = await programme(client)
    path = f"/api/v1/settings/document-checklists/{prog['id']}"

    empty = (await client.get(path)).json()
    assert empty["items"] == [] and empty["min_passport_validity_months"] == 6
    # A passport is per person, never for the whole file; validity needs its unit.
    bad = await client.put(
        path, json={"items": [{"name": "Passport", "applies_to": "file", "is_passport": True}]}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "passport_per_person"
    bad = await client.put(path, json={"items": [{"name": "X", "validity_count": 3}]})
    assert bad.status_code == 422
    saved = await save_checklist(client, prog["id"], CHECKLIST)
    assert [i["name"] for i in saved["items"]] == [i["name"] for i in CHECKLIST]
    marriage = saved["items"][2]
    assert (marriage["needs_apostille"], marriage["needs_translation"]) == (True, True)
    summary = next(
        s
        for s in (await client.get("/api/v1/settings/document-checklists")).json()
        if s["program"]["id"] == prog["id"]
    )
    assert (summary["item_count"], summary["required_count"]) == (7, 6)

    # Head of Processing can look but not change.
    await sign_in(client, head)
    assert (await client.get(path)).status_code == 200
    assert (await client.put(path, json={"items": []})).status_code == 403

    # Opening a file copies the main applicant's items and the file's own items.
    await sign_in(client, admin)
    file = await open_file(client, prog["id"])
    tab = await docs(client, file["id"])
    assert tab["checklist_items"] == 7
    [whole, main] = tab["groups"]
    assert whole["applicant"] is None and names(whole) == ["Investment form"]
    assert names(main) == ["Passport", "Bank statement", "CV"]
    assert tab["progress"] == {"required": 3, "done": 0, "percent": 0}
    assert file["documents"] == {"required": 3, "done": 0, "percent": 0}

    # Adding dependants copies what applies to each.
    base = f"/api/v1/processing/files/{file['id']}/applicants"
    today = processing_rules.local_date(now_utc())
    for person in (
        {"full_name": "Sara Spouse", "relationship": "spouse"},
        {"full_name": "Omar Adult", "relationship": "child",
         "date_of_birth": today.replace(year=today.year - 20).isoformat()},
        {"full_name": "Lina Young", "relationship": "child",
         "date_of_birth": today.replace(year=today.year - 5).isoformat()},
        {"full_name": "Old Parent", "relationship": "parent", "is_included": False},
    ):  # fmt: skip
        assert (await client.post(base, json=person)).status_code == 201
    tab = await docs(client, file["id"])
    by_name = {g["applicant"]["full_name"]: names(g) for g in tab["groups"] if g["applicant"]}
    assert by_name["Sara Spouse"] == ["Passport", "Marriage certificate"]
    assert by_name["Omar Adult"] == ["Passport", "Birth certificate", "Police certificate"]
    assert by_name["Lina Young"] == ["Passport", "Birth certificate"]
    assert "Old Parent" not in by_name  # not included: nothing asked for yet

    # Including the parent later asks for their documents.
    parent = next(a for a in (await client.get(f"/api/v1/processing/files/{file['id']}")).json()[
        "applicants"] if a["full_name"] == "Old Parent")  # fmt: skip
    changed = await client.patch(
        f"/api/v1/processing/applicants/{parent['id']}", json={"is_included": True}
    )
    assert changed.status_code == 200, changed.text
    tab = await docs(client, file["id"])
    parent_group = next(
        g for g in tab["groups"] if g["applicant"] and g["applicant"]["id"] == parent["id"]
    )
    assert names(parent_group) == ["Passport", "Police certificate"]

    # Removing a document from the file: Update from checklist doesn't bring it back, but a
    # new checklist item is added.
    cv = find(tab, "CV")
    removed = await client.delete(f"/api/v1/processing/documents/{cv['id']}")
    assert removed.status_code == 200 and "CV" not in names(removed.json()["groups"][1])
    await save_checklist(
        client,
        prog["id"],
        [{**i, "id": s["id"]} for i, s in zip(CHECKLIST, saved["items"], strict=True)]
        + [{"name": "Proof of address", "applies_to": "main"}],
    )
    assert "Proof of address" not in names((await docs(client, file["id"]))["groups"][1])
    synced = await client.post(f"/api/v1/processing/files/{file['id']}/documents/sync", json={})
    assert synced.status_code == 200, synced.text
    assert names(synced.json()["groups"][1]) == ["Passport", "Bank statement", "Proof of address"]
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    assert timeline[0]["type"] == "documents_requested" and timeline[0]["meta"]["count"] == 1

    # Retiring a checklist item leaves files alone; a document added by hand is file-only.
    first = {**CHECKLIST[0], "id": saved["items"][0]["id"]}
    trimmed = await save_checklist(client, prog["id"], [first])
    assert len(trimmed["items"]) == 1
    added = await client.post(
        f"/api/v1/processing/files/{file['id']}/documents",
        json={"name": "Sponsor letter", "applicant_id": None, "is_required": False},
    )
    assert added.status_code == 201, added.text
    whole = added.json()["groups"][0]
    assert names(whole) == ["Investment form", "Sponsor letter"]
    assert whole["documents"][1]["created_from"] == "manual"


@pytest.mark.anyio
@pytest.mark.live_db
async def test_upload_verify_versions_and_missing_list(client, make_user, drive):
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    assistant = await make_user("case_assistant")
    other_manager = await make_user("case_manager")
    seller = await make_user("agent")
    await sign_in(client, admin)
    prog = await programme(client)
    await save_checklist(client, prog["id"], CHECKLIST)
    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    assigned = await client.post(
        f"/api/v1/processing/files/{file['id']}/assign",
        json={"case_manager_user_id": str(manager.id), "support_user_ids": [str(assistant.id)]},
    )
    assert assigned.status_code == 200, assigned.text

    await sign_in(client, manager)
    tab = await docs(client, file["id"])
    assert tab["allowed"] == {"edit": True, "verify": True} and tab["max_upload_mb"] == 25
    passport = find(tab, "Passport")
    assert "Passport" in tab["missing_text"] and file["file_number"] in tab["missing_text"]
    assert "Last 6 months, stamped by the bank" in tab["missing_text"]

    # Only PDF, JPG, PNG and HEIC, up to 25 MB.
    start = f"/api/v1/processing/documents/{passport['id']}/uploads"
    wrong = await client.post(start, json={"file_name": "a.docx", "size_bytes": 10})
    assert wrong.status_code == 422 and wrong.json()["code"] == "file_type"
    big = await client.post(start, json={"file_name": "a.pdf", "size_bytes": 26 * 1024 * 1024})
    assert big.status_code == 422 and big.json()["code"] == "file_size"
    heic = await client.post(start, json={"file_name": "IMG_1.HEIC", "size_bytes": 10})
    assert heic.status_code == 200, heic.text  # an iPhone photo with no type from the browser

    # Nothing uploaded and original not seen: can't verify yet.
    early = await patch(client, passport["id"], status="verified")
    assert early.status_code == 422 and early.json()["code"] == "nothing_to_verify"

    tab = await upload(client, drive, passport["id"], b"%PDF-1 first")
    passport = find(tab, "Passport")
    assert passport["status"] == "received" and [v["version"] for v in passport["versions"]] == [2]
    # The folders: TEG Files / <Programme> / <File no. - Client> / <Applicant>.
    version = passport["versions"][0]
    stored = next(f for f, _ in drive.files.values() if f.name.startswith("Passport v2"))
    folder = stored.parents[0]
    path = []
    while folder in drive.folders and folder != drive.root_folder_id:
        name, folder = drive.folders[folder]
        path.insert(0, name)
    assert path == ["TEG Files", prog["name"], f"{file['file_number']} - {file['client_name']}",
                    file["client_name"]]  # fmt: skip

    # Download through the CRM in parts (no Drive link).
    got = await client.get(f"/api/v1/processing/document-versions/{version['id']}/file?part=0")
    assert got.status_code == 200 and got.content == b"%PDF-1 first"
    assert got.headers["x-parts"] == "1" and got.headers["x-file-type"] == "application/pdf"

    # Needs correction needs a reason; a new upload brings it back to Received.
    no_reason = await patch(client, passport["id"], status="needs_correction")
    assert no_reason.status_code == 422 and no_reason.json()["code"] == "reason_required"
    fix = await patch(client, passport["id"], status="needs_correction", status_reason="Blurred")
    assert find(fix.json(), "Passport")["status_reason"] == "Blurred"
    assert "please send again: Blurred" in fix.json()["missing_text"]
    tab = await upload(client, drive, passport["id"], b"%PDF-1 second, sharper")
    passport = find(tab, "Passport")
    assert passport["status"] == "received" and [v["version"] for v in passport["versions"]] == [
        3,
        2,
    ]  # newest first; the abandoned HEIC upload used number 1

    # Submitted only after verified.
    early = await patch(client, passport["id"], status="submitted")
    assert early.status_code == 422 and early.json()["code"] == "verify_first"
    ok = await patch(client, passport["id"], status="verified")
    assert ok.status_code == 200, ok.text
    passport = find(ok.json(), "Passport")
    assert passport["verified_by"]["id"] == str(manager.id) and passport["verified_at"]
    assert ok.json()["progress"] == {"required": 3, "done": 1, "percent": 33}
    assert "Passport" not in ok.json()["missing_text"].split("Documents we still need:")[1]

    # Not applicable needs a reason and leaves progress.
    form = find(ok.json(), "Investment form", None)
    na = await patch(client, form["id"], status="not_applicable", status_reason="Paid by wire")
    assert na.json()["progress"] == {"required": 2, "done": 1, "percent": 50}

    # The support assistant verifies on this file; original seen is enough without an upload.
    await sign_in(client, assistant)
    bank = find(await docs(client, file["id"]), "Bank statement")
    seen = await patch(client, bank["id"], status="verified", original_seen=True)
    assert seen.status_code == 200, seen.text
    assert seen.json()["progress"]["percent"] == 100
    assert "received all the documents" not in seen.json()["missing_text"]  # optional CV left

    # A sales agent (view only) can't change documents; another case manager can't see them.
    await sign_in(client, seller)
    assert (await patch(client, bank["id"], status="requested")).status_code == 403
    await sign_in(client, other_manager)
    assert (await client.get(f"/api/v1/processing/files/{file['id']}/documents")).status_code == 404

    # The applicant with uploads can't be removed (untick Included instead).
    await sign_in(client, admin)
    spouse = await client.post(
        f"/api/v1/processing/files/{file['id']}/applicants",
        json={"full_name": "Sara Spouse", "relationship": "spouse"},
    )
    sara = next(a for a in spouse.json()["applicants"] if a["full_name"] == "Sara Spouse")
    marriage = find(await docs(client, file["id"]), "Marriage certificate", "spouse")
    await upload(client, drive, marriage["id"], b"%PDF cert")
    blocked = await client.delete(f"/api/v1/processing/applicants/{sara['id']}")
    assert blocked.status_code == 422 and blocked.json()["code"] == "applicant_has_documents"
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    assert {"document_uploaded", "document_status"} <= {t["type"] for t in timeline}


@pytest.mark.anyio
@pytest.mark.live_db
async def test_expiry_dates_and_passport_validity(client, make_user):
    await sign_in(client, await make_user("super_admin"))
    prog = await programme(client, months=6)
    await save_checklist(client, prog["id"], CHECKLIST)
    file = await open_file(client, prog["id"], target_submission_date=(
        date.today() + timedelta(days=120)).isoformat())  # fmt: skip
    tab = await docs(client, file["id"])
    today = processing_rules.local_date(now_utc())

    # A passport with 3 months left is short of the programme's 6; the applicant's passport
    # expiry follows the document.
    passport = find(tab, "Passport")
    soon = add_months(today, 3)
    changed = await patch(client, passport["id"], expires_on=soon.isoformat())
    passport = find(changed.json(), "Passport")
    assert passport["warnings"] == ["passport_short", "expires_before_target"]
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    main = next(a for a in detail["applicants"] if a["relationship"] == "main")
    assert main["passport_expiry"] == soon.isoformat() and main["passport_warning"] is True

    # A bank statement valid 3 months from its issue date: expiry is worked out; issued four
    # months ago it has expired.
    bank = find(tab, "Bank statement")
    old = add_months(today, -4)
    changed = await patch(client, bank["id"], issued_on=old.isoformat())
    bank = find(changed.json(), "Bank statement")
    assert bank["expires_on"] == add_months(old, 3).isoformat() and bank["warnings"] == ["expired"]
    fresh = await patch(client, bank["id"], issued_on=(today - timedelta(days=70)).isoformat())
    bank = find(fresh.json(), "Bank statement")
    assert "expiring_soon" in bank["warnings"] and "expired" not in bank["warnings"]


@pytest.mark.anyio
@pytest.mark.live_db
async def test_documents_stage_gate(client, make_user, drive):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    prog = await programme(client, gate=True)
    stages_path = f"/api/v1/settings/processing-stages/{prog['id']}"
    listed = (await client.get(stages_path)).json()
    assert [s["documents_verified"] for s in listed["stages"]] == [False, False, True, False]
    await save_checklist(client, prog["id"], [CHECKLIST[0], CHECKLIST[5]])  # passport + CV
    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    assert [s["documents_verified"] for s in file["stages"]] == [False, False, True, False]
    stages = file["stages"]
    move = f"/api/v1/processing/files/{file['id']}/stage"

    await sign_in(client, manager)
    to_docs = await client.post(move, json={"to_stage_id": stages[1]["id"], "checked": []})
    assert to_docs.status_code == 200, to_docs.text
    blocked = await client.post(move, json={"to_stage_id": stages[2]["id"], "checked": []})
    assert blocked.status_code == 422 and blocked.json()["code"] == "stage_rules"
    assert "0 of 1" in blocked.json()["detail"]

    # Head of Processing can override with a reason.
    await sign_in(client, head)
    over = await client.post(
        move,
        json={"to_stage_id": stages[2]["id"], "checked": [], "override_reason": "Client abroad"},
    )
    assert over.status_code == 200, over.text
    back = await client.post(move, json={"to_stage_id": stages[1]["id"], "checked": []})
    assert back.status_code == 200, back.text

    # Once the required documents are verified (the optional CV doesn't count), it moves.
    await sign_in(client, manager)
    passport = find(await docs(client, file["id"]), "Passport")
    await upload(client, drive, passport["id"], b"%PDF pass")
    assert (await patch(client, passport["id"], status="verified")).status_code == 200
    ok = await client.post(move, json={"to_stage_id": stages[2]["id"], "checked": []})
    assert ok.status_code == 200, ok.text

    # Turning the gate off is a rule change: same version, running files follow it.
    await sign_in(client, admin)
    plain = [dict(s) for s in STAGES]
    saved = await client.put(stages_path, json={"stages": plain})
    assert saved.status_code == 200 and saved.json()["version"] == listed["version"]
    assert not any(s["documents_verified"] for s in saved.json()["stages"])
