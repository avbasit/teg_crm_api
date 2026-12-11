"""Marketing material for TEG staff: Drive mirror, folders, uploads, downloads, rights."""

import pytest
from test_b2b_tracking_api import as_staff, fakes  # noqa: F401 - fixtures

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

BIG = b"v" * (3 * 1024 * 1024 + 10)  # two download parts


def root_of(drive) -> str:
    return next(
        fid for fid, (name, _) in drive.folders.items() if name == "Staff Marketing Material"
    )


async def upload(client, drive, parent_id, name: str, mime: str, data: bytes):
    ticket = await client.post(
        "/api/v1/library/uploads",
        json={
            "parent_id": parent_id,
            "file_name": name,
            "mime_type": mime,
            "size_bytes": len(data),
        },
    )
    assert ticket.status_code == 200, ticket.text
    body = ticket.json()
    file = drive.receive(f"fake-drive://{body['upload_url'].rsplit('/', 1)[-1]}", data)
    done = await client.post(
        "/api/v1/library/uploads/complete",
        json={"document_id": body["document_id"], "drive_file_id": file.id},
    )
    assert done.status_code == 204, done.text
    return file


async def test_library_mirror_upload_download_and_rights(client, make_user, fakes):  # noqa: F811
    drive, _email = fakes
    await as_staff(client, await make_user("marketing_manager"))
    first = (await client.get("/api/v1/library")).json()
    assert first["items"] == [] and first["max_upload_mb"] == 100
    root = root_of(drive)

    folder = await client.post("/api/v1/library/folders", json={"name": "  Brochures / 2027 "})
    assert folder.status_code == 201, folder.text
    brochures = folder.json()
    assert brochures["name"] == "Brochures - 2027" and brochures["parent_id"] is None
    await upload(
        client, drive, brochures["id"], "Golden Visa.pdf", "application/pdf", b"%PDF-1.4 x"
    )
    await upload(client, drive, None, "Reel.mp4", "video/mp4", BIG)

    # Someone works in Drive directly: a subfolder with a file, and a Google Doc.
    sub = await drive.create_folder(
        "Social posts",
        next(fid for fid, (name, _) in drive.folders.items() if name == "Brochures - 2027"),
    )
    drive.drop("Post 1.png", "image/png", b"\x89PNG..", sub)
    drive.drop("Script", "application/vnd.google-apps.document", b"", root)
    page = (await client.post("/api/v1/library/sync", json={})).json()
    by_name = {i["name"]: i for i in page["items"]}
    assert set(by_name) == {
        "Brochures - 2027",
        "Golden Visa.pdf",
        "Reel.mp4",
        "Social posts",
        "Post 1.png",
        "Script",
    }
    assert by_name["Social posts"]["parent_id"] == brochures["id"]
    assert by_name["Post 1.png"]["parent_id"] == by_name["Social posts"]["id"]
    assert by_name["Post 1.png"]["kind"] == "image" and by_name["Post 1.png"]["source"] == "drive"
    assert by_name["Golden Visa.pdf"]["source"] == "upload"
    assert by_name["Script"]["kind"] == "google" and not by_name["Script"]["downloadable"]

    # Every staff member can view and download (in parts), but not change anything.
    await as_staff(client, await make_user("agent"))
    seen = (await client.get("/api/v1/library")).json()
    assert {i["name"] for i in seen["items"]} == set(by_name)
    url = f"/api/v1/library/{by_name['Reel.mp4']['id']}/file"
    one = await client.get(url, params={"part": 0})
    two = await client.get(url, params={"part": 1})
    assert one.headers["x-parts"] == "2" and one.content + two.content == BIG
    doc = await client.get(f"/api/v1/library/{by_name['Script']['id']}/file")
    assert doc.status_code == 422 and doc.json()["code"] == "open_in_drive"
    assert (await client.post("/api/v1/library/folders", json={"name": "X"})).status_code == 403
    assert (await client.delete(f"/api/v1/library/{brochures['id']}")).status_code == 403
    assert (await client.post("/api/v1/library/sync", json={})).status_code == 403

    # Removing a folder takes everything inside with it.
    await as_staff(client, await make_user("administrator"))
    too_big = await client.post(
        "/api/v1/library/uploads",
        json={
            "file_name": "huge.mov",
            "mime_type": "video/quicktime",
            "size_bytes": 101 * 1024 * 1024,
        },
    )
    assert too_big.status_code == 422 and too_big.json()["code"] == "file_size"
    gone = await client.delete(f"/api/v1/library/{brochures['id']}")
    assert gone.status_code == 204, gone.text
    left = (await client.get("/api/v1/library")).json()
    assert {i["name"] for i in left["items"]} == {"Reel.mp4", "Script"}

    # A file deleted in Drive disappears at the next check.
    reel = next(i for i in left["items"] if i["name"] == "Reel.mp4")
    drive.files.pop(next(fid for fid, (f, _) in drive.files.items() if f.name == "Reel.mp4"))
    after = (await client.post("/api/v1/library/sync", json={})).json()
    assert reel["id"] not in {i["id"] for i in after["items"]}


async def test_partner_material_is_separate(client, make_user, fakes):  # noqa: F811
    await as_staff(client, await make_user("head_of_sales"))
    assert (await client.get("/api/v1/library")).status_code == 200
    assert (await client.get("/api/v1/b2b/marketing")).status_code == 403
