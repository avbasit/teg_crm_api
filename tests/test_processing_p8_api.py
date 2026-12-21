"""Processing P8 part 1: management reports (and Excel), Archive offline."""

import io
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.processing import FileActivity, FilePayment, ProcessingFile, StageMove
from app.services import processing_reports
from tests.test_processing_p1_api import sign_in
from tests.test_processing_p3_api import (  # noqa: F401 - the drive fixture
    drive,
    open_file,
    programme,
    save_checklist,
    upload,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]


def test_default_period_is_twelve_months():
    from datetime import date

    assert processing_reports.default_period(date(2026, 12, 22)) == (
        date(2026, 1, 1),
        date(2026, 12, 22),
    )
    assert processing_reports.default_period(date(2026, 3, 5)) == (
        date(2025, 4, 1),
        date(2026, 3, 5),
    )


async def close(db_session_factory, file_id: str, status: str, reason: str | None = None):
    """Close a file directly (the status gates are tested elsewhere), with its submission."""
    now = datetime.now(UTC)
    async with db_session_factory() as session:
        file = await session.get(ProcessingFile, uuid.UUID(file_id))
        file.status, file.closed_at, file.close_reason = status, now, reason
        session.add(
            FileActivity(
                file_id=file.id,
                type="status_changed",
                meta={"from": "active", "to": "submitted"},
                occurred_at=now - timedelta(days=1),
            )
        )
        await session.commit()


async def test_reports_page_and_excel(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    prog = await programme(client)
    files = [
        await open_file(client, prog["id"], case_manager_user_id=str(manager.id)) for _ in range(4)
    ]
    await close(db_session_factory, files[0]["id"], "completed")
    await close(db_session_factory, files[1]["id"], "refused", "Source of funds not shown")
    await close(db_session_factory, files[2]["id"], "withdrawn", "Client changed plans")
    async with db_session_factory() as session:
        first = uuid.UUID(files[3]["id"])
        stages = [s["id"] for s in files[3]["stages"]]
        session.add_all(
            [
                StageMove(file_id=first, from_stage_id=uuid.UUID(stages[0]),
                          to_stage_id=uuid.UUID(stages[1]), kind="forward", days_in_previous=4),
                StageMove(file_id=uuid.UUID(files[0]["id"]), from_stage_id=uuid.UUID(stages[0]),
                          to_stage_id=uuid.UUID(stages[1]), kind="forward", days_in_previous=10),
            ]
        )  # fmt: skip
        org = (await session.get(ProcessingFile, first)).organization_id
        for amount, state in ((Decimal("1000"), "paid"), (Decimal("500"), "due")):
            session.add(
                FilePayment(
                    organization_id=org,
                    file_id=first,
                    kind="charge",
                    type="teg_fee",
                    label=f"TEG fee {state}",
                    amount=amount,
                    currency="AED",
                    status=state,
                    paid_on=datetime.now(UTC).date() if state == "paid" else None,
                )
            )
        await session.commit()

    got = await client.get("/api/v1/processing/reports", params={"program_id": prog["id"]})
    assert got.status_code == 200, got.text
    report = got.json()
    this_month = datetime.now(processing_reports.HEAD_OFFICE_TZ).strftime("%Y-%m")
    month = next(m for m in report["months"] if m["month"] == this_month)
    assert (month["opened"], month["submitted"], month["completed"], month["refused"]) == (
        4,
        3,
        1,
        1,
    )
    assert report["by_programme"][0]["open_now"] == 1
    outcomes = report["outcomes"]
    assert outcomes["approval_rate"] == 0.5 and outcomes["withdrawn"] == 1
    assert outcomes["refusal_reasons"] == [{"reason": "Source of funds not shown", "count": 1}]
    onboarding = next(s for s in report["stage_times"] if s["stage"] == "Onboarding")
    assert (onboarding["count"], onboarding["average_days"], onboarding["median_days"]) == (
        2,
        7.0,
        7.0,
    )
    assert report["end_to_end"]["count"] == 1
    assert report["handover"]["count"] == 4
    [load] = [w for w in report["workload"] if w["name"] == manager.full_name]
    assert load["open"] == 1
    money = report["money"]["total"]
    assert (money["files"], money["received"], money["outstanding"]) == (4, "1000.00", "500.00")
    assert report["can_export"] is True
    assert prog["id"] in [p["id"] for p in report["programmes"]]

    # Excel: one sheet per section, logged as a download.
    xlsx = await client.get("/api/v1/processing/reports/export", params={"program_id": prog["id"]})
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(xlsx.content))
    assert {"By month", "Outcomes", "Stage times", "Workload", "Money by programme"} <= set(
        book.sheetnames
    )
    logs = (await client.get("/api/v1/audit-logs", params={"entity_type": "export"})).json()
    assert logs["items"][0]["entity_id"] == "report:processing"

    # Head of Processing sees it too; a case manager doesn't.
    await sign_in(client, head)
    assert (await client.get("/api/v1/processing/reports")).status_code == 200
    await sign_in(client, manager)
    assert (await client.get("/api/v1/processing/reports")).status_code == 403
    bad = await client.get(
        "/api/v1/processing/reports",
        params={"date_from": "2026-05-01", "date_to": "2026-04-01"},
    )
    assert bad.status_code in (403, 422)


async def test_archive_offline(client, make_user, db_session_factory, drive):  # noqa: F811
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    prog = await programme(client)
    await save_checklist(client, prog["id"], [{"name": "Passport", "applies_to": "everyone"}])
    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    tab = (await client.get(f"/api/v1/processing/files/{file['id']}/documents")).json()
    passport = tab["groups"][0]["documents"][0]
    uploaded = await upload(client, drive, passport["id"], b"%PDF-1.4 passport " + b"x" * 200)
    version = uploaded["groups"][0]["documents"][0]["versions"][0]
    path = f"/api/v1/processing/files/{file['id']}/archive"

    # Only a closed file (completed, refused or withdrawn) is archived.
    early = await client.get(path)
    assert early.status_code == 422 and early.json()["code"] == "not_archivable"
    await close(db_session_factory, file["id"], "completed")
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    assert detail["allowed"]["archive"] is True

    pack = await client.get(path)
    assert pack.status_code == 200, pack.text
    body = pack.json()
    assert [i["path"] for i in body["items"]] == [
        f"Documents/{file['client_name']}/Passport v1.pdf"
    ]
    assert file["file_number"] in body["index_text"] and body["zip_name"].endswith("archive.zip")

    # A case manager can't archive; a stale count is refused.
    await sign_in(client, manager)
    assert (await client.get(path)).status_code == 403
    await sign_in(client, admin)
    stale = await client.post(path, json={"item_count": 5})
    assert stale.status_code == 409 and stale.json()["code"] == "archive_changed"

    stored = list(drive.files)
    assert stored
    done = await client.post(path, json={"item_count": 1})
    assert done.status_code == 204, done.text
    assert not set(stored) & set(drive.files)  # moved out of Drive
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    assert detail["archived_at"] and detail["archived_documents"] == 1
    assert detail["allowed"]["archive"] is False and detail["allowed"]["statuses"] == []

    # Downloads and reopening stop; the record (and its timeline) stays.
    gone = await client.get(f"/api/v1/processing/document-versions/{version['id']}/file")
    assert gone.status_code == 422 and gone.json()["code"] == "archived_offline"
    reopen = await client.post(
        f"/api/v1/processing/files/{file['id']}/status", json={"status": "active"}
    )
    assert reopen.status_code == 422 and reopen.json()["code"] == "archived_offline"
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    assert timeline[0]["type"] == "archived_offline"
    async with db_session_factory() as session:
        row = await session.scalar(
            select(ProcessingFile).where(ProcessingFile.id == uuid.UUID(file["id"]))
        )
        assert row.archived_by_user_id == admin.id
