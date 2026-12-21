"""Processing P7: the partner's view of their clients' files, uploads, status updates, @mentions."""

import pytest

from tests.test_b2b_tracking_api import (  # noqa: F401 - fixtures
    PDF,
    as_partner,
    as_staff,
    fakes,
    lead_of,
    register,
    world,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

STAGES = [
    {"name": "Onboarding", "client_label": "Getting started"},
    {"name": "Docs chase", "client_label": "Collecting documents"},
    {"name": "Filed", "partner_milestone": "stage_3", "client_label": "Submitted"},
    {"name": "QA internal"},
]  # fmt: skip
CHECKLIST = [
    {"name": "Passport", "applies_to": "everyone", "is_passport": True},
    {"name": "Bank statement", "applies_to": "main"},
]


async def partner_file(client, partner, programme, admin, case_manager):
    """A partner's client with a file at its first stage; returns (registration, file)."""
    await as_partner(client, partner)
    registration = await register(client, programme)
    await as_staff(client, admin)
    lead_id = await lead_of(client, partner["id"])
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{programme}", json={"stages": STAGES}
    )
    assert saved.status_code == 200, saved.text
    checklist = await client.put(
        f"/api/v1/settings/document-checklists/{programme}", json={"items": CHECKLIST}
    )
    assert checklist.status_code == 200, checklist.text
    won = next(
        s["id"]
        for s in (await client.get("/api/v1/settings/lead-statuses")).json()
        if s["reference"] == "deal_closed"
    )
    await client.post(
        f"/api/v1/leads/{lead_id}/activities", json={"type": "call", "outcome": "answered"}
    )
    await client.patch(f"/api/v1/leads/{lead_id}/status", json={"status_id": won})
    opened = await client.post(f"/api/v1/leads/{lead_id}/processing-files", json={})
    assert opened.status_code == 201, opened.text
    file = opened.json()
    assigned = await client.post(
        f"/api/v1/processing/files/{file['id']}/assign",
        json={"case_manager_user_id": str(case_manager.id), "support_user_ids": []},
    )
    assert assigned.status_code == 200, assigned.text
    return registration, file


async def partner_upload(client, drive, document_id: str, data: bytes = PDF):
    started = await client.post(
        f"/api/v1/partner/file-documents/{document_id}/upload",
        json={"file_name": "passport.pdf", "mime_type": "application/pdf", "size_bytes": len(data)},
    )
    if started.status_code != 200:
        return started
    ticket = started.json()
    stored = drive.receive("fake-drive://" + ticket["upload_url"].rsplit("/", 1)[1], data)
    return await client.post(
        "/api/v1/partner/file-documents/complete",
        json={"document_id": ticket["document_id"], "drive_file_id": stored.id},
    )


async def test_partner_sees_the_file_and_uploads(client, world, make_user, fakes):  # noqa: F811
    drive, email = fakes
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    partner = await world["make_partner"]()
    other = await world["make_partner"]()
    registration, file = await partner_file(client, partner, world["programmes"][0], admin, manager)
    stages = {s["name"]: s["id"] for s in file["stages"]}
    notes = f"/api/v1/processing/files/{file['id']}/notes"
    await client.post(notes, json={"body": "Margin is thin on this one", "visibility": "internal"})
    await client.post(
        notes,
        json={
            "body": f"Please send the passport scan @{manager.username}",
            "visibility": "partner",
        },
    )

    # A stage with a client-facing label (not mapped to a milestone) is shared and emailed.
    sent = len(email.sent)
    moved = await client.post(
        f"/api/v1/processing/files/{file['id']}/stage", json={"to_stage_id": stages["Docs chase"]}
    )
    assert moved.status_code == 200, moved.text
    assert len(email.sent) == sent + 1
    assert email.sent[-1].subject == "Update on Nadia Rahman: Collecting documents"

    # The partner sees the client-facing stage, the checklist and only notes meant for them.
    await as_partner(client, partner)
    got = await client.get(f"/api/v1/partner/clients/{registration['id']}")
    assert got.status_code == 200, got.text
    [seen] = got.json()["files"]
    assert (seen["stage"], seen["status"], seen["stage_number"]) == (
        "Collecting documents",
        "in_progress",
        2,
    )
    assert [n["body"] for n in seen["notes"]] == ["Please send the passport scan"]
    assert {d["name"]: d["status"] for d in seen["documents"]} == {
        "Passport": "needed",
        "Bank statement": "needed",
    }
    assert seen["missing"] == 2
    for hidden in (
        "Margin is thin",
        manager.full_name,
        admin.full_name,
        "Docs chase",
        f"@{manager.username}",
    ):
        assert hidden not in got.text
    timeline = [e["message"] for e in got.json()["timeline"] if e["message"]]
    assert any("is now at: Collecting documents" in m for m in timeline)

    # The partner uploads the passport: it arrives as Received and rings the case manager.
    passport = next(d for d in seen["documents"] if d["name"] == "Passport")
    done = await partner_upload(client, drive, passport["id"])
    assert done.status_code == 204, done.text
    seen = (await client.get(f"/api/v1/partner/clients/{registration['id']}")).json()["files"][0]
    passport = next(d for d in seen["documents"] if d["name"] == "Passport")
    assert passport["status"] == "with_teg" and passport["can_upload"] and seen["missing"] == 1

    # Another partner can't see the file, its documents or finish someone else's upload.
    await as_partner(client, other)
    assert (await client.get(f"/api/v1/partner/clients/{registration['id']}")).status_code == 404
    assert (await partner_upload(client, drive, passport["id"])).status_code == 404

    await as_staff(client, manager)
    tab = (await client.get(f"/api/v1/processing/files/{file['id']}/documents")).json()
    staff_passport = next(
        d for g in tab["groups"] for d in g["documents"] if d["name"] == "Passport"
    )
    assert staff_passport["status"] == "received"
    assert staff_passport["versions"][0]["by_partner"] is True
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    assert any(i["title"] == "Partner uploaded: Passport" for i in bell)

    # Once TEG verifies it, the partner can't replace it.
    verified = await client.patch(
        f"/api/v1/processing/documents/{passport['id']}", json={"status": "verified"}
    )
    assert verified.status_code == 200, verified.text
    await as_partner(client, partner)
    seen = (await client.get(f"/api/v1/partner/clients/{registration['id']}")).json()["files"][0]
    passport = next(d for d in seen["documents"] if d["name"] == "Passport")
    assert passport["status"] == "accepted" and not passport["can_upload"]
    closed = await partner_upload(client, drive, passport["id"])
    assert closed.status_code == 422 and closed.json()["code"] == "document_closed"

    # A compliance hold reads as a plain "on hold".
    await as_staff(client, admin)
    held = await client.post(
        f"/api/v1/processing/files/{file['id']}/status",
        json={"status": "on_hold_compliance", "reason": "Checking"},
    )
    assert held.status_code == 200, held.text
    await as_partner(client, partner)
    got = await client.get(f"/api/v1/partner/clients/{registration['id']}")
    assert got.json()["files"][0]["status"] == "on_hold" and "compliance" not in got.text.lower()


async def test_status_update_and_mentions(client, world, make_user, fakes):  # noqa: F811
    _drive, email = fakes
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    partner = await world["make_partner"]()
    registration, file = await partner_file(client, partner, world["programmes"][0], admin, manager)
    path = f"/api/v1/processing/files/{file['id']}/status-update"

    draft = await client.get(path)
    assert draft.status_code == 200, draft.text
    body = draft.json()
    assert "*Getting started*" in body["text"] and "Passport" in body["text"]
    assert body["text"].startswith("Hello Nadia,") and admin.full_name not in body["text"]
    assert body["partner_email"] == partner["email"] and body["client_email"]

    sent = len(email.sent)
    posted = await client.post(path, json={"text": body["text"], "channel": "email_partner"})
    assert posted.status_code == 204, posted.text
    assert len(email.sent) == sent + 1 and email.sent[-1].to == partner["email"]
    assert (await client.post(path, json={"text": "Hi", "channel": "whatsapp"})).status_code == 204
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    updates = [e for e in timeline if e["type"] == "status_update_sent"]
    assert {e["meta"]["channel"] for e in updates} == {"email_partner", "whatsapp"}

    # The partner sees the updates as notes from TEG.
    await as_partner(client, partner)
    seen = (await client.get(f"/api/v1/partner/clients/{registration['id']}")).json()["files"][0]
    assert {n["body"] for n in seen["notes"]} == {body["text"], "Hi"}

    # @username in a note rings that colleague's bell (never the writer's).
    await as_staff(client, admin)
    note = await client.post(
        f"/api/v1/processing/files/{file['id']}/notes",
        json={
            "body": f"@{manager.username} can you chase the bank statement? cc @{admin.username}"
        },
    )
    assert note.status_code == 201, note.text
    assert note.json()["meta"]["mentions"] == [manager.full_name]
    await as_staff(client, manager)
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    mention = next(i for i in bell if i["title"].endswith("mentioned you"))
    assert mention["link"].endswith("?tab=timeline")
