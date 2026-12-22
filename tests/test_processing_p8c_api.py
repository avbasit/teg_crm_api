"""Processing P8 part 2b: document views in the audit log, audit filters, subject access."""

import io

import pytest

from tests.test_processing_p1_api import sign_in
from tests.test_processing_p3_api import (  # noqa: F401 - the drive fixture
    drive,
    open_file,
    programme,
    save_checklist,
    upload,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]


async def setup(client, drive):  # noqa: F811
    prog = await programme(client)
    await save_checklist(client, prog["id"], [{"name": "Passport", "applies_to": "everyone"}])
    file = await open_file(client, prog["id"])
    tab = (await client.get(f"/api/v1/processing/files/{file['id']}/documents")).json()
    passport = tab["groups"][0]["documents"][0]
    done = await upload(client, drive, passport["id"], b"%PDF-1.4 passport scan")
    version = done["groups"][0]["documents"][0]["versions"][0]
    return file, version


async def test_document_views_and_audit_filters(client, make_user, drive):  # noqa: F811
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    file, version = await setup(client, drive)

    got = await client.get(f"/api/v1/processing/document-versions/{version['id']}/file")
    assert got.status_code == 200
    logs = await client.get(
        "/api/v1/audit-logs",
        params={"file_number": file["file_number"], "action": "document_viewed"},
    )
    assert logs.status_code == 200, logs.text
    [entry] = logs.json()["items"]
    assert entry["entity_label"] == file["file_number"]
    assert entry["changes"]["document"] == "Passport" and entry["changes"]["kind"] == "document"
    assert entry["actor"]["id"] == str(admin.id)

    whole = (
        await client.get("/api/v1/audit-logs", params={"file_number": file["file_number"]})
    ).json()
    assert {"file_opened", "document_uploaded", "document_viewed"} <= {
        e["action"] for e in whole["items"]
    }
    mine = (
        await client.get(
            "/api/v1/audit-logs",
            params={"actor_user_id": str(admin.id), "date_from": "2099-01-01"},
        )
    ).json()
    assert mine["total"] == 0
    none = (await client.get("/api/v1/audit-logs", params={"file_number": "TEG-NOPE"})).json()
    assert none["total"] == 0
    people = (await client.get("/api/v1/audit-logs/people")).json()
    assert str(admin.id) in {p["id"] for p in people}
    bad = await client.get(
        "/api/v1/audit-logs", params={"date_from": "2026-05-02", "date_to": "2026-05-01"}
    )
    assert bad.status_code == 422


async def test_subject_access_export(client, make_user, drive):  # noqa: F811
    admin = await make_user("super_admin")
    officer = await make_user("compliance_officer")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    file, _version = await setup(client, drive)
    lead_id = file["lead"]["id"]
    path = f"/api/v1/leads/{lead_id}/data-export"

    pack = await client.get(path)
    assert pack.status_code == 200, pack.text
    body = pack.json()
    assert [i["path"] for i in body["items"]] == [
        f"Documents/{file['file_number']}/{file['client_name']}/Passport v1.pdf"
    ]
    assert file["client_name"] in body["index_text"] and body["zip_name"].endswith(".zip")
    logs = (await client.get("/api/v1/audit-logs", params={"entity_type": "export"})).json()
    assert logs["items"][0]["entity_id"] == "subject_access"

    book = await client.get(body["workbook_url"])
    assert book.status_code == 200 and book.content[:2] == b"PK"
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(book.content))
    assert {"Person", "Leads", "Processing files", "Applicant records", "Documents"} <= set(
        wb.sheetnames
    )
    files = wb["Processing files"]
    assert files.cell(row=2, column=1).value == file["file_number"]

    # The Compliance Officer may run it; a case manager may not.
    await sign_in(client, officer)
    assert (await client.get(path)).status_code == 200
    await sign_in(client, manager)
    assert (await client.get(path)).status_code == 403
    assert (await client.get(f"{path}/workbook")).status_code == 403
