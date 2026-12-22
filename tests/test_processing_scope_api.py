"""Who sees which processing files (decided 22 Dec 2026, migration 0042).

Sales Manager: their own files and their reporting line's. Partnerships Manager: their
own files and every file that came from a partner. A second role gives the wider of the
two, but never every file.
"""

import uuid

import pytest
from sqlalchemy import select, update

from app.models.identity import Role, User
from app.models.partners import Partner
from app.models.processing import ProcessingFile
from tests.test_processing_p1_api import programme_with_stages, sign_in


async def new_file(client, programme_id: str, tag: str, name: str) -> str:
    made = await client.post(
        "/api/v1/processing/files",
        json={"client_name": f"{name} {tag}", "program_id": programme_id},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def visible(client, tag: str) -> set[str]:
    listed = await client.get("/api/v1/processing/files", params={"search": tag, "limit": 200})
    assert listed.status_code == 200, listed.text
    return {item["client_name"].split()[0] for item in listed.json()["items"]}


async def opens(client, file_id: str) -> bool:
    return (await client.get(f"/api/v1/processing/files/{file_id}")).status_code == 200


@pytest.mark.anyio
@pytest.mark.live_db
async def test_sales_and_partnerships_managers_see_only_their_files(
    client, make_user, db_session_factory
):
    admin = await make_user("super_admin")
    boss = await make_user("sales_manager")
    seller = await make_user("agent", reports_to=boss)
    stranger = await make_user("agent")
    partners_lead = await make_user("partnerships_manager")
    both = await make_user("sales_manager")
    tag = uuid.uuid4().hex[:8]

    await sign_in(client, admin)
    programme = await programme_with_stages(client)
    files = {
        name: await new_file(client, programme["id"], tag, name)
        for name in ("Admin", "Boss", "Seller", "Stranger", "Partner", "Both")
    }
    async with db_session_factory() as session:
        partner = Partner(organization_id=admin.organization_id, code=f"P{tag}"[:12])
        session.add(partner)
        await session.flush()
        owners = {"Boss": boss, "Seller": seller, "Stranger": stranger, "Both": both}
        for name, owner in owners.items():
            await session.execute(
                update(ProcessingFile)
                .where(ProcessingFile.id == uuid.UUID(files[name]))
                .values(sales_owner_user_id=owner.id)
            )
        await session.execute(
            update(ProcessingFile)
            .where(ProcessingFile.id == uuid.UUID(files["Partner"]))
            .values(partner_id=partner.id)
        )
        pm_role = await session.scalar(
            select(Role.id).where(
                Role.organization_id == admin.organization_id,
                Role.key == "partnerships_manager",
            )
        )
        await session.execute(update(User).where(User.id == both.id).values(second_role_id=pm_role))
        await session.commit()

    # Super Admin: everything.
    assert await visible(client, tag) == set(files)

    # Sales Manager: own and reporting line (not the Super Admin's, not a stranger's).
    await sign_in(client, boss)
    assert await visible(client, tag) == {"Boss", "Seller"}
    assert await opens(client, files["Seller"]) and not await opens(client, files["Admin"])
    board = await client.get("/api/v1/processing/board", params={"program_id": programme["id"]})
    assert board.status_code == 200, board.text
    assert tag not in board.text.replace(f"Boss {tag}", "").replace(f"Seller {tag}", "")

    # Partnerships Manager: partner files only (plus their own).
    await sign_in(client, partners_lead)
    assert await visible(client, tag) == {"Partner"}
    assert not await opens(client, files["Admin"])

    # Sales Manager + Partnerships Manager: own, (empty) reporting line and partner files.
    await sign_in(client, both)
    assert await visible(client, tag) == {"Both", "Partner"}
    assert not await opens(client, files["Admin"]) and not await opens(client, files["Boss"])
