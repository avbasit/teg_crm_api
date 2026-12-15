"""Marketing material for partners: upload, Drive pick-up, terms, downloads in parts, emails."""

import uuid

import pytest
from test_b2b_tracking_api import as_partner, as_staff, fakes, world  # noqa: F401 - fixtures

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PDF = b"%PDF-1.4\n% flyer\n" + b"x" * 500


def folder(drive, programme_name: str, kind_folder: str) -> str:
    """The FakeDrive folder ``Marketing Material/<programme>/<kind_folder>``."""
    parent = next(fid for fid, (name, _) in drive.folders.items() if name == programme_name)
    return next(
        fid for fid, (name, up) in drive.folders.items() if name == kind_folder and up == parent
    )


async def upload(client, programme_id: str, kind: str, data: bytes, name: str, drive) -> None:
    ticket = await client.post(
        "/api/v1/b2b/marketing/uploads",
        json={
            "program_id": programme_id,
            "kind": kind,
            "file_name": name,
            "mime_type": "application/pdf",
            "size_bytes": len(data),
        },
    )
    assert ticket.status_code == 200, ticket.text
    body = ticket.json()
    file = drive.receive(f"fake-drive://{body['upload_url'].rsplit('/', 1)[-1]}", data)
    done = await client.post(
        "/api/v1/b2b/marketing/uploads/complete",
        json={"document_id": body["document_id"], "drive_file_id": file.id},
    )
    assert done.status_code == 204, done.text


async def test_upload_terms_download_and_email(client, world, make_user, fakes):  # noqa: F811
    drive, email = fakes
    partner = await world["make_partner"]()  # has programme 0 only
    other = await world["make_partner"]()
    await as_staff(client, await make_user("partnerships_manager"))
    page = (await client.get("/api/v1/b2b/marketing")).json()
    assert any(p["id"] == world["programmes"][0] for p in page["programmes"])

    await upload(client, world["programmes"][0], "flyer", PDF, "Zeta Flyer A4.pdf", drive)
    await upload(client, world["programmes"][1], "flyer", PDF, "Other programme.pdf", drive)
    told = [m for m in email.sent if m.subject == "New marketing material from TEG"]
    assert {m.to for m in told} == {partner["email"], other["email"]}
    assert "Zeta Flyer A4 (flyer)" in told[0].text
    assert all("Other programme" not in m.text for m in told)  # nobody has programme 1

    bad = await client.post(
        "/api/v1/b2b/marketing/uploads",
        json={
            "program_id": world["programmes"][0],
            "kind": "flyer",
            "file_name": "x.png",
            "mime_type": "image/png",
            "size_bytes": 10,
        },
    )
    assert bad.status_code == 422 and bad.json()["code"] == "file_type"

    await as_partner(client, partner)
    view = (await client.get("/api/v1/partner/marketing")).json()
    assert [p["id"] for p in view["programmes"]] == [world["programmes"][0]]
    flyer = view["programmes"][0]["materials"][0]
    assert flyer["title"] == "Zeta Flyer A4" and flyer["kind"] == "flyer"
    assert view["terms_accepted_at"] is None and len(view["terms"]) >= 4

    url = f"/api/v1/partner/marketing/{flyer['id']}/file"
    blocked = await client.get(url)
    assert blocked.status_code == 409 and blocked.json()["code"] == "terms_required"
    accepted = await client.post("/api/v1/partner/marketing/accept-terms", json={})
    assert accepted.json()["terms_accepted_at"] is not None
    got = await client.get(url)
    assert got.status_code == 200 and got.content == PDF and got.headers["x-parts"] == "1"

    # Material of a programme the partner doesn't have is out of reach.
    await as_staff(client, await make_user("super_admin"))
    page = (await client.get("/api/v1/b2b/marketing")).json()
    zeta = next(p for p in page["programmes"] if p["id"] == world["programmes"][0])
    assert zeta["materials"][0]["downloads"] == 1
    foreign = next(p for p in page["programmes"] if p["id"] == world["programmes"][1])
    await as_partner(client, partner)
    other_file = await client.get(f"/api/v1/partner/marketing/{foreign['materials'][0]['id']}/file")
    assert other_file.status_code == 404


async def test_files_dropped_in_drive_are_picked_up(client, world, make_user, fakes):  # noqa: F811
    drive, email = fakes
    partner = await world["make_partner"]()
    await as_staff(client, await make_user("administrator"))
    await client.get("/api/v1/b2b/marketing")  # creates the folders

    name = (await client.get("/api/v1/b2b/marketing")).json()
    programme = next(p for p in name["programmes"] if p["id"] == world["programmes"][0])
    target = folder(drive, programme["name"], "Process flow")
    dropped = drive.drop("How it works.pdf", "application/pdf", PDF, target)
    drive.drop("notes.txt", "text/plain", b"ignored", target)

    synced = (await client.post("/api/v1/b2b/marketing/sync", json={})).json()
    mine = next(p for p in synced["programmes"] if p["id"] == world["programmes"][0])
    assert [(m["title"], m["kind"], m["source"]) for m in mine["materials"]] == [
        ("How it works", "process_flow", "drive")
    ]
    assert any(m.to == partner["email"] and "How it works" in m.text for m in email.sent)

    # Replaced in Drive (new content): partners hear it was updated.
    file, _ = drive.files[dropped.id]
    drive.files[dropped.id] = (file.__class__(**{**file.__dict__, "md5": "changed"}), PDF)
    await client.post("/api/v1/b2b/marketing/sync", json={})
    assert "Updated: " in email.sent[-1].text

    # Deleted in Drive: gone from the CRM too.
    await drive.delete(dropped.id)
    synced = (await client.post("/api/v1/b2b/marketing/sync", json={})).json()
    mine = next(p for p in synced["programmes"] if p["id"] == world["programmes"][0])
    assert mine["materials"] == []


async def test_large_files_download_in_parts_and_staff_can_withdraw(
    client,
    world,  # noqa: F811
    make_user,
    fakes,  # noqa: F811
):
    drive, _email = fakes
    partner = await world["make_partner"]()
    await as_staff(client, await make_user("super_admin"))
    await client.get("/api/v1/b2b/marketing")
    page = (await client.get("/api/v1/b2b/marketing")).json()
    programme = next(p for p in page["programmes"] if p["id"] == world["programmes"][0])
    big = b"%PDF-1.7\n" + bytes(range(256)) * 28_000  # ~7 MB
    drive.drop("Brochure.pdf", "application/pdf", big, folder(drive, programme["name"], "Flyers"))
    await client.post("/api/v1/b2b/marketing/sync", json={})

    await as_partner(client, partner)
    await client.post("/api/v1/partner/marketing/accept-terms", json={})
    material = (await client.get("/api/v1/partner/marketing")).json()["programmes"][0]["materials"][
        0
    ]
    url = f"/api/v1/partner/marketing/{material['id']}/file"
    first = await client.get(url)
    parts = int(first.headers["x-parts"])
    assert parts == 3
    content = first.content + b"".join(
        [(await client.get(url, params={"part": i})).content for i in range(1, parts)]
    )
    assert content == big

    await as_staff(client, await make_user("super_admin"))
    gone = await client.delete(f"/api/v1/b2b/marketing/{material['id']}")
    assert gone.status_code == 204
    await as_partner(client, partner)
    assert (await client.get(url)).status_code == 404


async def test_marketing_page_rights(client, make_user, fakes):  # noqa: F811
    await as_staff(client, await make_user("agent"))
    assert (await client.get("/api/v1/b2b/marketing")).status_code == 403


async def test_upload_through_the_relay_when_google_is_blocked(client, world, make_user, fakes):  # noqa: F811
    _drive, _email = fakes
    await as_staff(client, await make_user("partnerships_manager"))
    data = b"%PDF-1.4\n" + b"r" * (300 * 1024)
    ticket = (
        await client.post(
            "/api/v1/b2b/marketing/uploads",
            json={
                "program_id": world["programmes"][0],
                "kind": "flyer",
                "file_name": "Relayed.pdf",
                "mime_type": "application/pdf",
                "size_bytes": len(data),
            },
        )
    ).json()
    session = f"fake-drive://{ticket['upload_url'].rsplit('/', 1)[-1]}"
    relay = "/api/v1/b2b/drive-relay"
    octet = {"Content-Type": "application/octet-stream", "X-Drive-Upload-Url": session}
    status = await client.put(relay, params={"start": 0, "total": len(data)}, headers=octet)
    assert status.json() == {"done": False, "file_id": None, "received": 0}
    half = 256 * 1024
    first = await client.put(
        relay, params={"start": 0, "total": len(data)}, headers=octet, content=data[:half]
    )
    assert first.json()["received"] == half
    last = await client.put(
        relay, params={"start": half, "total": len(data)}, headers=octet, content=data[half:]
    )
    assert last.json()["done"] is True
    done = await client.post(
        "/api/v1/b2b/marketing/uploads/complete",
        json={"document_id": ticket["document_id"], "drive_file_id": last.json()["file_id"]},
    )
    assert done.status_code == 204, done.text

    evil = await client.put(
        relay,
        params={"start": 0, "total": 10},
        headers={
            "Content-Type": "application/octet-stream",
            "X-Drive-Upload-Url": "https://example.com/x",
        },
    )
    assert evil.status_code == 422 and evil.json()["code"] == "invalid_upload_url"


async def test_document_checklist_upload(client, world, make_user, fakes):  # noqa: F811
    drive, email = fakes
    partner = await world["make_partner"]()
    await as_staff(client, await make_user("partnerships_manager"))
    await upload(client, world["programmes"][0], "document_checklist", PDF, "Checklist.pdf", drive)

    page = (await client.get("/api/v1/b2b/marketing")).json()
    mine = next(p for p in page["programmes"] if p["id"] == world["programmes"][0])
    assert [(m["title"], m["kind"]) for m in mine["materials"]] == [
        ("Checklist", "document_checklist")
    ]
    stored = next(f for f, _ in drive.files.values() if f.name == "Checklist.pdf")
    assert stored.parents == [folder(drive, mine["name"], "Document checklist")]
    told = next(m for m in email.sent if m.to == partner["email"])
    assert "Checklist (document checklist)" in told.text


async def test_new_programme_gets_folders_and_renames_follow(client, make_user, fakes):  # noqa: F811
    drive, _ = fakes
    await as_staff(client, await make_user("administrator"))
    code = f"MKT_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs", json={"code": code, "name": f"Prog {code}"}
    )
    assert made.status_code == 201, made.text
    programme = made.json()
    # Folders exist straight away, before any sync or page visit.
    for kind_folder in ("Flyers", "Process flow", "Document checklist"):
        assert folder(drive, f"Prog {code}", kind_folder)
    page = (await client.get("/api/v1/b2b/marketing")).json()
    assert any(p["id"] == programme["id"] for p in page["programmes"])

    renamed = await client.patch(
        f"/api/v1/settings/programs/{programme['id']}", json={"name": f"Renamed {code}"}
    )
    assert renamed.status_code == 200, renamed.text
    names = {name for name, _ in drive.folders.values()}
    assert f"Renamed {code}" in names and f"Prog {code}" not in names

    hidden = f"HID_{uuid.uuid4().hex[:6].upper()}"
    await client.post(
        "/api/v1/settings/programs",
        json={"code": hidden, "name": f"Internal {hidden}", "offered_to_partners": False},
    )
    assert f"Internal {hidden}" not in {name for name, _ in drive.folders.values()}
