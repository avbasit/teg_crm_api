"""Processing P1: stage lists per programme, opening files, stages, status, applicants."""

import random
import uuid

import pytest
from sqlalchemy import text

from app.services.processing_service import file_number

PASSWORD = "Correct-Horse-42"


async def sign_in(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text


async def won_status(client) -> str:
    return next(
        s["id"]
        for s in (await client.get("/api/v1/settings/lead-statuses")).json()
        if s["reference"] == "deal_closed"
    )


async def make_lead(client, program_id: str, *, won: str | None = None) -> dict:
    made = await client.post(
        "/api/v1/leads",
        json={
            "first_name": "Amira",
            "last_name": f"Client {uuid.uuid4().hex[:4]}",
            "phone": f"+97150{random.randint(1_000_000, 9_999_999)}",
        },
    )
    assert made.status_code == 201, made.text
    lead = made.json()
    edit = await client.patch(f"/api/v1/leads/{lead['id']}", json={"program_id": program_id})
    assert edit.status_code == 200, edit.text
    await client.post(
        f"/api/v1/leads/{lead['id']}/activities", json={"type": "call", "outcome": "answered"}
    )
    if won:
        done = await client.patch(f"/api/v1/leads/{lead['id']}/status", json={"status_id": won})
        assert done.status_code == 200, done.text
    return lead


STAGES = [
    {"name": "Onboarding", "expected_days": 3, "exit_criteria": ["Engagement letter signed"]},
    {"name": "Document collection", "expected_days": 21, "client_label": "Collecting documents"},
    {"name": "RFE", "is_mandatory": False},
    {"name": "Submitted", "expected_days": 5, "partner_milestone": "stage_2"},
    {"name": "Approved"},
]  # fmt: skip


async def programme_with_stages(client) -> dict:
    """A new CBI programme with a five-stage list (signed in as Super Admin)."""
    code = f"P1_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs",
        json={"code": code, "name": f"Test {code}", "category": "cbi",
              "min_passport_validity_months": 18},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    programme = made.json()
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{programme['id']}", json={"stages": STAGES}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1
    return programme


def test_file_number_format():
    assert file_number("CBI", 2026, 142) == "TEG-CBI-2026-0142"
    assert file_number("RBI", 2027, 12345) == "TEG-RBI-2027-12345"


@pytest.mark.anyio
@pytest.mark.live_db
async def test_starting_stage_lists_and_menus(client, make_user):
    await sign_in(client, await make_user("super_admin"))
    lists = {
        s["program"]["code"]: s
        for s in (await client.get("/api/v1/settings/processing-stages")).json()
    }
    assert lists["KN_CBI"]["stage_count"] == 11 and lists["KN_CBI"]["version"] == 1
    assert lists["USA_EB5"]["stage_count"] == 12
    assert lists["AE_GV"]["stage_count"] == 8
    assert lists["STUDENT"]["stage_count"] == 8
    eb5 = (
        await client.get(f"/api/v1/settings/processing-stages/{lists['USA_EB5']['program']['id']}")
    ).json()
    rfe = next(s for s in eb5["stages"] if s["name"].startswith("RFE"))
    assert rfe["is_mandatory"] is False
    assert [s["partner_milestone"] for s in eb5["stages"][:3]] == [None, "stage_1", "stage_2"]

    me = (await client.get("/api/v1/auth/me")).json()
    assert me["permissions"]["settings.processing_stages"]["edit"]
    assert me["permissions"]["processing.files"]["assign"]

    # Only the Super Admin changes stage lists.
    await sign_in(client, await make_user("administrator"))
    target = f"/api/v1/settings/processing-stages/{lists['KN_CBI']['program']['id']}"
    assert (await client.get(target)).status_code == 200
    assert (await client.put(target, json={"stages": STAGES})).status_code == 403
    await sign_in(client, await make_user("case_manager"))
    assert (await client.get(target)).status_code == 403
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["permissions"]["processing.files"]["edit"]
    assert not me["permissions"]["processing.files"]["assign"]  # fmt: skip


@pytest.mark.anyio
@pytest.mark.live_db
async def test_stage_list_versions(client, make_user):
    await sign_in(client, await make_user("super_admin"))
    programme = await programme_with_stages(client)
    path = f"/api/v1/settings/processing-stages/{programme['id']}"
    dup = await client.put(path, json={"stages": [{"name": "A"}, {"name": "a "}]})
    assert dup.status_code == 422
    # No file yet: edited in place.
    edited = await client.put(path, json={"stages": [*STAGES, {"name": "Passport issued"}]})
    assert (edited.json()["version"], len(edited.json()["stages"])) == (1, 6)

    won = await won_status(client)
    lead = await make_lead(client, programme["id"], won=won)
    opened = await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json={})
    assert opened.status_code == 201, opened.text
    file = opened.json()

    # Now a file uses version 1: saving makes version 2, the file keeps version 1.
    v2 = await client.put(path, json={"stages": STAGES[:2]})
    assert (v2.json()["version"], v2.json()["files_on_version"]) == (2, 0)
    again = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    assert again["template_version"] == 1 and len(again["stages"]) == 6
    summary = {
        s["program"]["id"]: s
        for s in (await client.get("/api/v1/settings/processing-stages")).json()
    }
    assert summary[programme["id"]]["open_files"] == 1
    assert summary[programme["id"]]["stage_count"] == 2


@pytest.mark.anyio
@pytest.mark.live_db
async def test_open_file_from_won_lead(client, make_user, db_session_factory):
    await make_user("super_admin")
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programme = await programme_with_stages(client)
    agent = await make_user("agent")
    manager = await make_user("case_manager")
    await sign_in(client, agent)
    lead = await make_lead(client, programme["id"])

    not_won = await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json={})
    assert not_won.status_code == 422 and not_won.json()["code"] == "lead_not_won"
    await client.patch(
        f"/api/v1/leads/{lead['id']}/status", json={"status_id": await won_status(client)}
    )

    # The sales agent opens the file but can't name a case manager.
    named = await client.post(
        f"/api/v1/leads/{lead['id']}/processing-files",
        json={"case_manager_user_id": str(manager.id)},
    )
    assert named.status_code == 403
    opened = await client.post(
        f"/api/v1/leads/{lead['id']}/processing-files", json={"priority": "high"}
    )
    assert opened.status_code == 201, opened.text
    file = opened.json()
    assert file["file_number"].startswith("TEG-CBI-")
    assert file["program"]["id"] == programme["id"]
    assert file["sales_owner"]["id"] == str(agent.id)
    assert file["current_stage"]["name"] == "Onboarding" and file["status"] == "active"
    assert file["priority"] == "high"
    assert [a["relationship"] for a in file["applicants"]] == ["main"]
    assert file["applicants"][0]["full_name"] == file["client_name"]
    assert file["allowed"]["edit"] is False  # an agent views files they sold

    twice = await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json={})
    assert twice.status_code == 409 and file["file_number"] in twice.json()["detail"]

    files = (await client.get(f"/api/v1/leads/{lead['id']}/processing-files")).json()
    assert [f["id"] for f in files] == [file["id"]]
    mine = (await client.get("/api/v1/processing/files", params={"mine": True})).json()
    assert file["id"] in {f["id"] for f in mine["items"]}
    timeline = (await client.get(f"/api/v1/leads/{lead['id']}/activities")).json()
    assert any(e["type"] == "processing_file_opened" for e in timeline)

    # The case manager can't see it until assigned.
    await sign_in(client, manager)
    assert (await client.get(f"/api/v1/processing/files/{file['id']}")).status_code == 404
    await sign_in(client, admin)
    staff = (await client.get("/api/v1/processing/options")).json()["staff"]
    assert str(manager.id) in {s["id"] for s in staff}
    assert str(agent.id) not in {s["id"] for s in staff}
    assigned = await client.post(
        f"/api/v1/processing/files/{file['id']}/assign",
        json={"case_manager_user_id": str(manager.id), "support_user_ids": []},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["case_manager"]["id"] == str(manager.id)
    bad = await client.post(
        f"/api/v1/processing/files/{file['id']}/assign",
        json={"case_manager_user_id": str(agent.id)},
    )
    assert bad.status_code == 422

    await sign_in(client, manager)
    seen = await client.get(f"/api/v1/processing/files/{file['id']}")
    assert seen.status_code == 200 and seen.json()["allowed"]["edit"]
    bell = (await client.get("/api/v1/notifications")).json()
    assert any(i["kind"] == "processing" and i["link"].endswith(file["id"]) for i in bell["items"])

    async with db_session_factory() as session:
        actions = (
            (
                await session.execute(
                    text("SELECT action FROM audit_logs WHERE entity_id = :id ORDER BY created_at"),
                    {"id": file["id"]},
                )
            )
            .scalars()
            .all()
        )
    assert actions[:2] == ["file_opened", "file_assigned"]


@pytest.mark.anyio
@pytest.mark.live_db
async def test_stage_moves_and_overrides(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programme = await programme_with_stages(client)
    manager = await make_user("case_manager")
    lead = await make_lead(client, programme["id"], won=await won_status(client))
    file = (
        await client.post(
            f"/api/v1/leads/{lead['id']}/processing-files",
            json={"case_manager_user_id": str(manager.id)},
        )
    ).json()
    stages = {s["name"]: s["id"] for s in file["stages"]}
    move = f"/api/v1/processing/files/{file['id']}/stage"

    await sign_in(client, manager)
    unticked = await client.post(move, json={"to_stage_id": stages["Document collection"]})
    assert unticked.status_code == 422 and "Engagement letter signed" in unticked.text
    ok = await client.post(
        move,
        json={"to_stage_id": stages["Document collection"], "checked": ["Engagement letter signed"],
              "comment": "Client signed on the call"},
    )  # fmt: skip
    assert ok.status_code == 200, ok.text
    assert ok.json()["current_stage"]["name"] == "Document collection"
    # RFE is optional: skipped freely.
    skip = await client.post(move, json={"to_stage_id": stages["Submitted"]})
    assert skip.status_code == 200, skip.text
    states = {s["name"]: s["state"] for s in skip.json()["stages"]}
    assert states == {"Onboarding": "done", "Document collection": "done", "RFE": "skipped",
                      "Submitted": "current", "Approved": "upcoming"}  # fmt: skip
    # Backward is allowed and logged.
    back = await client.post(move, json={"to_stage_id": stages["Document collection"]})
    assert back.status_code == 200
    # Skipping the mandatory "Submitted" needs a Head of Processing override.
    jump = await client.post(move, json={"to_stage_id": stages["Approved"]})
    assert jump.status_code == 422 and jump.json()["code"] == "stage_rules"

    await sign_in(client, admin)
    no_reason = await client.post(move, json={"to_stage_id": stages["Approved"]})
    assert no_reason.json()["code"] == "override_reason_required"
    forced = await client.post(
        move,
        json={
            "to_stage_id": stages["Approved"],
            "override_reason": "Approved directly by the unit",
        },
    )
    assert forced.status_code == 200, forced.text
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    kinds = [e["meta"].get("kind") for e in timeline if e["type"] == "stage_moved"]
    assert kinds == ["override", "backward", "forward", "forward"]
    assert timeline[0]["meta"]["override_reason"] == "Approved directly by the unit"
    assert "Client signed on the call" in {e["body"] for e in timeline}


@pytest.mark.anyio
@pytest.mark.live_db
async def test_status_applicants_references_and_notes(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programme = await programme_with_stages(client)
    manager = await make_user("case_manager")
    assistant = await make_user("case_assistant")
    lead = await make_lead(client, programme["id"], won=await won_status(client))
    file = (
        await client.post(
            f"/api/v1/leads/{lead['id']}/processing-files",
            json={"case_manager_user_id": str(manager.id), "support_user_ids": [str(assistant.id)]},
        )
    ).json()
    base = f"/api/v1/processing/files/{file['id']}"
    assert [s["id"] for s in file["support_staff"]] == [str(assistant.id)]

    await sign_in(client, assistant)
    spouse = await client.post(
        f"{base}/applicants",
        json={"full_name": "Sara Client", "relationship": "spouse", "nationality": "pk",
              "passport_number": " ab123 ", "passport_expiry": "2027-01-31"},
    )  # fmt: skip
    assert spouse.status_code == 201, spouse.text
    sara = next(a for a in spouse.json()["applicants"] if a["relationship"] == "spouse")
    assert (sara["nationality"], sara["passport_number"]) == ("PK", "AB123")
    assert sara["passport_warning"] is True  # programme needs 18 months of validity
    second_main = await client.post(
        f"{base}/applicants", json={"full_name": "X Y", "relationship": "main"}
    )
    assert second_main.status_code == 422
    changed = await client.patch(
        f"/api/v1/processing/applicants/{sara['id']}",
        json={"passport_expiry": "2035-01-01", "is_included": False},
    )
    sara = next(a for a in changed.json()["applicants"] if a["id"] == sara["id"])
    assert (sara["passport_warning"], sara["is_included"]) == (False, False)
    main = next(a for a in changed.json()["applicants"] if a["relationship"] == "main")
    assert (await client.delete(f"/api/v1/processing/applicants/{main['id']}")).status_code == 422

    ref = await client.post(
        f"{base}/references", json={"kind": "ciu_file_number", "value": "CIU-7781"}
    )
    assert ref.status_code == 201
    assert [(r["kind"], r["value"]) for r in ref.json()["references"]] == [
        ("ciu_file_number", "CIU-7781")
    ]
    note = await client.post(
        f"{base}/notes", json={"body": "Called the client", "visibility": "internal"}
    )
    assert note.status_code == 201

    # Assistants work on files but don't close them.
    hold = await client.post(f"{base}/status", json={"status": "on_hold_client"})
    assert hold.json()["code"] == "reason_required"
    hold = await client.post(
        f"{base}/status", json={"status": "on_hold_client", "reason": "Travelling"}
    )
    assert hold.status_code == 200 and hold.json()["status"] == "on_hold_client"
    assert "cancelled" not in hold.json()["allowed"]["statuses"]
    cancel = await client.post(f"{base}/status", json={"status": "cancelled", "reason": "x"})
    assert cancel.status_code == 403
    jump = await client.post(f"{base}/status", json={"status": "completed"})
    assert jump.json()["code"] == "status_not_allowed"

    await sign_in(client, admin)
    closed = await client.post(
        f"{base}/status", json={"status": "withdrawn", "reason": "Client withdrew"}
    )
    assert closed.status_code == 200
    assert closed.json()["closed_at"] and closed.json()["close_reason"] == "Client withdrew"
    assert closed.json()["allowed"]["edit"] is False
    blocked = await client.post(f"{base}/references", json={"kind": "receipt", "value": "R1"})
    assert blocked.json()["code"] == "file_closed"
    reopened = await client.post(
        f"{base}/status", json={"status": "active", "reason": "Client is back"}
    )
    assert reopened.status_code == 200 and reopened.json()["closed_at"] is None

    listed = (
        await client.get("/api/v1/processing/files", params={"search": file["file_number"]})
    ).json()
    assert listed["total"] == 1
    assert (
        await client.get(
            "/api/v1/processing/files", params={"state": "closed", "search": file["file_number"]}
        )
    ).json()["total"] == 0


@pytest.mark.anyio
@pytest.mark.live_db
async def test_manual_file_and_numbering(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programme = await programme_with_stages(client)
    bare = await client.post(
        "/api/v1/settings/programs",
        json={
            "code": f"NS_{uuid.uuid4().hex[:5].upper()}",
            "name": f"No stages {uuid.uuid4().hex[:4]}",
        },
    )
    no_stages = await client.post(
        "/api/v1/processing/files", json={"client_name": "Walk In", "program_id": bare.json()["id"]}
    )
    assert no_stages.status_code == 422 and no_stages.json()["code"] == "no_stages"

    first = await client.post(
        "/api/v1/processing/files",
        json={
            "client_name": "  Walk   In ",
            "phone": "+971501234567",
            "program_id": programme["id"],
        },
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        "/api/v1/processing/files",
        json={"client_name": "Second One", "program_id": programme["id"]},
    )
    one, two = first.json()["file_number"], second.json()["file_number"]
    assert first.json()["client_name"] == "Walk In" and first.json()["lead"] is None
    prefix, n1 = one.rsplit("-", 1)
    assert two == f"{prefix}-{int(n1) + 1:04d}"

    await sign_in(client, await make_user("case_manager"))
    refused = await client.post(
        "/api/v1/processing/files",
        json={"client_name": "Not Allowed", "program_id": programme["id"]},
    )
    assert refused.status_code == 403


@pytest.mark.anyio
@pytest.mark.live_db
async def test_file_number_never_changes(client, make_user, db_session_factory):
    await sign_in(client, await make_user("super_admin"))
    programme = await programme_with_stages(client)
    made = await client.post(
        "/api/v1/processing/files",
        json={"client_name": "Fixed Number", "program_id": programme["id"]},
    )
    async with db_session_factory() as session:
        with pytest.raises(Exception, match="never changes"):
            await session.execute(
                text("UPDATE processing_files SET file_number = 'X' WHERE id = :id"),
                {"id": made.json()["id"]},
            )
