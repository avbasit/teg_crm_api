"""Processing P2: stage rules, file tasks, the pipeline board, hand-over time, file import."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models.identity import User
from app.models.processing import ProcessingFile
from app.services import processing_rules
from app.services.intake_service import now_utc
from app.services.processing_import import import_sheets, parse_sheet, phone_e164, same_person
from tests.test_processing_p1_api import make_lead, sign_in, won_status

RULED = [
    {"name": "Onboarding", "expected_days": 3, "task_title": "Send document checklist",
     "task_due_days": 2},
    {"name": "Documents", "expected_days": 10, "exit_criteria": ["All documents in"],
     "task_title": "Check documents", "notify": ["sales_owner", "head_of_processing"]},
    {"name": "Submitted", "notify": ["case_manager"]},
    {"name": "Approved"},
]  # fmt: skip


async def ruled_programme(client) -> dict:
    code = f"P2_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs", json={"code": code, "name": f"Test {code}", "category": "cbi"}
    )
    assert made.status_code == 201, made.text
    programme = made.json()
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{programme['id']}", json={"stages": RULED}
    )
    assert saved.status_code == 200, saved.text
    first = saved.json()["stages"][0]
    assert (first["task_title"], first["task_due_days"], first["notify"]) == (
        "Send document checklist",
        2,
        [],
    )
    return programme


async def bell(client) -> list[dict]:
    return (await client.get("/api/v1/notifications")).json()["items"]


@pytest.mark.anyio
@pytest.mark.live_db
async def test_stage_rules_tasks_notifications_and_due_dates(client, make_user):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    seller = await make_user("agent")
    await sign_in(client, admin)
    programme = await ruled_programme(client)
    won = await won_status(client)

    lead = await make_lead(client, programme["id"], won=won)
    assert (
        await client.patch(
            f"/api/v1/leads/{lead['id']}/owner", json={"owner_user_id": str(seller.id)}
        )
    ).status_code == 200
    opened = await client.post(
        f"/api/v1/leads/{lead['id']}/processing-files",
        json={"case_manager_user_id": str(manager.id)},
    )
    assert opened.status_code == 201, opened.text
    file = opened.json()
    today = processing_rules.local_date(now_utc())
    assert file["stage_due_on"] == (today + timedelta(days=3)).isoformat()
    assert file["deal_won_at"] is not None and file["handover_days"] == 0
    [task] = file["tasks"]
    assert task["title"] == "Send document checklist" and task["created_from"] == "stage_rule"
    assert task["assignee"]["id"] == str(manager.id)
    assert task["due_at"].startswith((today + timedelta(days=2)).isoformat())

    # The case manager sees the task in My Tasks (upcoming) and gets a bell line.
    await sign_in(client, manager)
    upcoming = (await client.get("/api/v1/tasks", params={"view": "upcoming"})).json()["items"]
    mine = next(t for t in upcoming if t["id"] == task["id"])
    assert mine["lead"] is None and mine["file"]["file_number"] == file["file_number"]
    assert any(i["title"] == "New file at Onboarding" for i in await bell(client))
    # File tasks are completed through /processing/tasks, not the lead task endpoint.
    assert (
        await client.patch(f"/api/v1/tasks/{task['id']}", json={"completed": True})
    ).status_code == 404
    done = await client.patch(f"/api/v1/processing/tasks/{task['id']}", json={"completed": True})
    assert done.status_code == 200 and done.json()["completed_at"], done.text

    # The case manager moves the file to Documents: a task for them; the sales owner and Head
    # of Processing are notified.
    moved = await client.post(
        f"/api/v1/processing/files/{file['id']}/stage",
        json={"to_stage_id": file["stages"][1]["id"], "checked": []},
    )
    assert moved.status_code == 200, moved.text
    moved = moved.json()
    assert moved["stage_due_on"] == (today + timedelta(days=10)).isoformat()
    assert [t["title"] for t in moved["tasks"] if not t["completed_at"]] == ["Check documents"]
    for person in (seller, head):
        await sign_in(client, person)
        assert any(
            i["title"] == "File moved to Documents" and "Task: Check documents" in i["body"]
            for i in await bell(client)
        ), person.username
    # The case manager made the move: no bell line for their own move.
    await sign_in(client, manager)
    assert not any(i["title"] == "File moved to Documents" for i in await bell(client))

    # A file without a case manager: the stage rule's task goes to the Head of Processing.
    await sign_in(client, admin)
    other = await make_lead(client, programme["id"], won=won)
    second = (await client.post(f"/api/v1/leads/{other['id']}/processing-files", json={})).json()
    assert second["tasks"][0]["assignee"]["id"] == str(head.id)

    # Manual file task; the Overview (sales follow-ups) leaves file tasks out.
    added = await client.post(
        f"/api/v1/processing/files/{second['id']}/tasks",
        json={"title": "Call the bank", "due_on": today.isoformat()},
    )
    assert added.status_code == 201, added.text
    assert {t["title"] for t in added.json()["tasks"]} == {
        "Send document checklist",
        "Call the bank",
    }
    timeline = (await client.get(f"/api/v1/processing/files/{second['id']}/timeline")).json()
    assert timeline[0]["type"] == "task_created"


@pytest.mark.anyio
@pytest.mark.live_db
async def test_rule_changes_apply_in_place(client, make_user):
    await sign_in(client, await make_user("super_admin"))
    programme = await ruled_programme(client)
    path = f"/api/v1/settings/processing-stages/{programme['id']}"
    lead = await make_lead(client, programme["id"], won=await won_status(client))
    assert (
        await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json={})
    ).status_code == 201

    # Only rules change: same version, running files follow the new rules.
    rules_only = [dict(s) for s in RULED]
    rules_only[2] = {**rules_only[2], "task_title": "Chase the unit", "notify": []}
    saved = (await client.put(path, json={"stages": rules_only})).json()
    assert saved["version"] == 1 and saved["files_on_version"] == 1
    assert saved["stages"][2]["task_title"] == "Chase the unit"
    # A structural change still makes a new version.
    structural = [*rules_only, {"name": "Passport issued"}]
    assert (await client.put(path, json={"stages": structural})).json()["version"] == 2
    bad = await client.put(path, json={"stages": [{"name": "A", "notify": ["finance"]}]})
    assert bad.status_code == 422


@pytest.mark.anyio
@pytest.mark.live_db
async def test_pipeline_board(client, make_user):
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    programme = await ruled_programme(client)
    won = await won_status(client)
    files = []
    for _ in range(3):
        lead = await make_lead(client, programme["id"], won=won)
        files.append(
            (await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json={})).json()
        )
    moved = await client.post(
        f"/api/v1/processing/files/{files[0]['id']}/stage",
        json={"to_stage_id": files[0]["stages"][1]["id"], "checked": []},
    )
    assert moved.status_code == 200, moved.text

    board = (
        await client.get("/api/v1/processing/board", params={"program_id": programme["id"]})
    ).json()
    assert board["program"]["id"] == programme["id"] and board["can_move"]
    counts = {c["name"]: c["count"] for c in board["columns"]}
    assert counts == {"Onboarding": 2, "Documents": 1, "Submitted": 0, "Approved": 0}
    assert any(p["id"] == programme["id"] and p["open_files"] == 3 for p in board["programs"])
    card = next(c for c in board["cards"] if c["id"] == files[0]["id"])
    assert card["column"] == "documents" and card["open_tasks"] == 2
    version = board["stages"][card["template_id"]]
    assert [s["name"] for s in version] == ["Onboarding", "Documents", "Submitted", "Approved"]
    assert version[1]["exit_criteria"] == ["All documents in"]
    assert board["handover"]["files"] == 3 and board["handover"]["average_days"] == 0

    # A new version renames a stage: files on version 1 at that stage go to "Older stage list".
    renamed = [dict(s) for s in RULED]
    renamed[1] = {**renamed[1], "name": "Document collection"}
    await client.put(
        f"/api/v1/settings/processing-stages/{programme['id']}", json={"stages": renamed}
    )
    board = (
        await client.get("/api/v1/processing/board", params={"program_id": programme["id"]})
    ).json()
    assert [c["key"] for c in board["columns"]][-1] == "__other"
    assert next(c for c in board["cards"] if c["id"] == files[0]["id"])["column"] == "__other"

    # A case manager sees only their own files on the board.
    await sign_in(client, await make_user("case_manager"))
    mine = (
        await client.get("/api/v1/processing/board", params={"program_id": programme["id"]})
    ).json()
    assert mine["cards"] == [] and not mine["can_override"]


def test_sheet_parsing():
    rows = [
        [None, None, None, None, None, "Intake", "Docs Collection", "Submitted", "Result"],
        ["File Number", "Client Source", "Processing Staff"],
        [1, "TEG", "Staff One", "Client Name", "Sara Test", "Completed", "Not Needed", "Awaiting"],
        [None, None, None, "Client Number", 971500000001],
        [None, None, None, "Client Email", "sara@example.com"],
        [None, None, None, "Spouse Name", "Omar Test", "Completed"],
        [None, None, None, "Child 1", "Lina Test"],
        [],
        [2, "B2B Partner", "Staff One", "Client Name", "Ali Test"],
        [None, None, None, "Client Number", "+92 300 1234567", "Completed", "Completed"],
        [None, None, None, "Family", "Spouse and 2 Children"],
    ]
    sheet = parse_sheet(" Test Tab ", rows)
    assert sheet.title == "Test Tab" and not sheet.problems
    assert sheet.stage_columns == ["Intake", "Docs Collection", "Submitted", "Result"]
    first, second = sheet.files
    assert (first.row, first.serial, first.source, first.staff) == (3, "1", "TEG", "Staff One")
    assert (first.client_name, first.email) == ("Sara Test", "sara@example.com")
    assert [(d.name, d.relationship) for d in first.dependants] == [
        ("Omar Test", "spouse"),
        ("Lina Test", "child"),
    ]
    # The spouse's own statuses don't count: only the main applicant's rows.
    assert first.statuses == {"Intake": "Completed", "Docs Collection": "Not Needed",
                              "Submitted": "Awaiting"}  # fmt: skip
    assert second.statuses == {"Intake": "Completed", "Docs Collection": "Completed"}
    assert second.family == "Spouse and 2 Children" and second.source == "B2B Partner"
    assert phone_e164("971500000001") == "+971500000001"
    assert phone_e164("+92 300 1234567") == "+923001234567"
    assert phone_e164("not a phone") is None
    assert same_person("ANWAR ALI", "Anwar Ali Khan") and not same_person(
        "Ali Shahzad", "Nadia Noor"
    )


@pytest.mark.anyio
@pytest.mark.live_db
async def test_import_sheet(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    programme = await ruled_programme(client)
    won = await won_status(client)
    lead = await make_lead(client, programme["id"], won=won)

    name = lead["full_name"].upper()
    rows = [
        [None] * 5 + ["Onboarding", "Document's", "Submitted", "Approved", "Extra"],
        ["File Number", "Client Source", "Processing Staff"],
        [1, "TEG", manager.username, "Client Name", name, "Completed", "Completed", "Call Sched."],
        [None, None, None, "Client Number", lead["phone"].lstrip("+")],
        [None, None, None, "Spouse Name", "Imported Spouse"],
        [2, "B2B Partner", "Nobody Known", "Client Name", "New Client", "Not Needed"],
        [None, None, None, "Client Email", f"new{uuid.uuid4().hex[:6]}@example.com"],
        [None, None, None, "Family", "Spouse and 4 Children"],
        [3, "TEG", None, "Client Name", None],
    ]  # fmt: skip
    sheet = parse_sheet(programme["name"], rows)
    async with db_session_factory() as session:
        actor = await session.scalar(select(User).where(User.id == admin.id))
        report = await import_sheets(session, actor, [sheet])
        await session.commit()
    counts = report.counts
    assert (counts["blocks"], counts["created"], counts["skipped_no_name"]) == (3, 2, 1)
    assert (counts["lead_matched"], counts["contact_new"]) == (1, 1)
    assert (counts["case_manager"], counts["no_case_manager"], counts["dependants"]) == (1, 1, 1)
    info = report.sheets[0]
    assert ("Document's", "Documents", "similar") in info["columns"]
    assert ("Extra", None, "unmatched") in info["columns"]
    assert info["at_stage"] == {"Documents": 1, "Submitted": 1}
    text = report.markdown(applied=True)
    assert name not in text and "New Client" not in text  # no client names
    assert "Nobody Known" in text  # staff names that didn't match are listed

    async with db_session_factory() as session:
        imported = (
            await session.scalars(
                select(ProcessingFile).where(
                    ProcessingFile.legacy_ref.like(f"{programme['name']} #%")
                )
            )
        ).all()
    by_ref = {f.legacy_ref: f for f in imported}
    first = by_ref[f"{programme['name']} #1"]
    assert first.lead_id == uuid.UUID(lead["id"]) and first.case_manager_user_id == manager.id
    assert first.deal_won_at is not None
    detail = (await client.get(f"/api/v1/processing/files/{first.id}")).json()
    assert [s["state"] for s in detail["stages"]] == ["done", "done", "current", "upcoming"]
    assert detail["tasks"] == []  # stage rules don't run on import
    assert detail["legacy_ref"] == f"{programme['name']} #1"
    assert [a["relationship"] for a in detail["applicants"]] == ["main", "spouse"]
    timeline = (await client.get(f"/api/v1/processing/files/{first.id}/timeline")).json()
    assert timeline[-1]["type"] == "imported"
    assert timeline[-1]["meta"]["sheet_status"] == "Call Sched."
    second = by_ref[f"{programme['name']} #2"]
    assert second.lead_id is None and second.case_manager_user_id is None
    assert second.current_stage.name == "Documents"  # Onboarding was not needed

    # Running again skips what was imported.
    async with db_session_factory() as session:
        actor = await session.scalar(select(User).where(User.id == admin.id))
        again = await import_sheets(session, actor, [sheet])
        await session.rollback()
    assert (again.counts["created"], again.counts["skipped_imported"]) == (0, 2)

    # A tab whose columns match none of the programme's stages is skipped, not guessed.
    wrong = parse_sheet(programme["name"], [[None] * 5 + ["Foo", "Bar"], *rows[1:3]])
    async with db_session_factory() as session:
        actor = await session.scalar(select(User).where(User.id == admin.id))
        skipped = await import_sheets(session, actor, [wrong])
        await session.rollback()
    assert (skipped.counts["created"], skipped.counts["skipped_tab"]) == (0, 1)
