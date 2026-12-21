"""P6 part 2: two-step sign-in, encrypted passport numbers and dates of birth, logged exports."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from app.core import pii
from app.core.config import get_settings
from app.models.identity import User
from app.models.processing import Applicant
from app.services import pii_backfill, two_factor
from app.services.two_factor import code_at, step_of
from tests.test_processing_p1_api import PASSWORD, sign_in
from tests.test_processing_p3_api import open_file, programme


@pytest.fixture
def key():
    config = get_settings()
    saved = config.integrations_secret_key
    config.integrations_secret_key = "test-integrations-key"
    yield
    config.integrations_secret_key = saved
    two_factor._deadlines.clear()  # noqa: SLF001


def test_rfc6238_codes_and_recovery_codes():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
    assert code_at(secret, 59 // 30) == "287082"  # RFC 6238 test vector (last 6 digits)
    assert code_at(secret, 1111111109 // 30) == "081804"
    codes = two_factor.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    assert two_factor.looks_like_recovery(codes[0]) and not two_factor.looks_like_recovery("123456")
    assert two_factor.hash_recovery(codes[0].lower()) == two_factor.hash_recovery(codes[0])


def test_passport_hash_ignores_spacing_and_case(key):  # noqa: ARG001
    assert pii.passport_hash(" ab 12-34 ") == pii.passport_hash("AB1234")
    assert pii.passport_hash("") is None
    sealed = pii.seal("AB1234")
    assert sealed and sealed.startswith(pii.TOKEN_PREFIX) and pii.unseal(sealed) == "AB1234"
    assert pii.seal(sealed) == sealed  # never encrypted twice
    assert pii.unseal("plain") == "plain"


def code_now(secret: str, ahead: int = 0) -> str:
    return code_at(secret, step_of(datetime.now(UTC)) + ahead)


async def login(client, user):
    client.cookies.clear()
    return await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )


@pytest.mark.anyio
@pytest.mark.live_db
async def test_two_factor_sign_in_trust_recovery_reset_and_deadline(
    client, make_user, db_session_factory, key
):  # noqa: ARG001
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    agent = await make_user("agent")

    # In the grace period nothing is asked.
    await sign_in(client, manager)
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["two_factor"]["enabled"] is False and me["two_factor"]["setup_required"] is False
    assert me["two_factor"]["required_from"] is not None

    # Set-up: scan, enter a code, get 10 recovery codes.
    setup = (await client.post("/api/v1/auth/2fa/setup", json={})).json()
    assert "<svg" in setup["qr_svg"] and setup["uri"].startswith("otpauth://totp/TEG%20CRM")
    secret = setup["secret"].replace(" ", "")
    wrong = await client.post("/api/v1/auth/2fa/enable", json={"code": "000000"})
    assert wrong.status_code == 422 and wrong.json()["code"] == "invalid_code"
    enabled = await client.post("/api/v1/auth/2fa/enable", json={"code": code_now(secret)})
    assert enabled.status_code == 200, enabled.text
    recovery = enabled.json()["codes"]
    assert len(recovery) == 10
    async with db_session_factory() as session:
        raw = await session.scalar(text(f"SELECT totp_secret FROM users WHERE id = '{manager.id}'"))
        assert raw.startswith(pii.TOKEN_PREFIX)  # the secret is encrypted

    # Sign-in now asks for the code; the code used at set-up can't be used again.
    needed = await login(client, manager)
    assert needed.status_code == 401 and needed.json()["code"] == "two_factor_required"
    assert two_factor.CHALLENGE_COOKIE in needed.cookies
    assert (await client.get("/api/v1/auth/me")).status_code == 401  # no session yet
    replay = await client.post("/api/v1/auth/login/code", json={"code": code_now(secret)})
    assert replay.status_code == 401 and replay.json()["code"] == "invalid_code"
    ok = await client.post(
        "/api/v1/auth/login/code", json={"code": code_now(secret, 1), "trust_device": True}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["two_factor"]["enabled"] is True
    trusted = ok.cookies.get(two_factor.TRUST_COOKIE)
    assert trusted

    # A trusted browser signs straight in.
    client.cookies.clear()
    client.cookies.set(two_factor.TRUST_COOKIE, trusted)
    again = await client.post(
        "/api/v1/auth/login", json={"username": manager.username, "password": PASSWORD}
    )
    assert again.status_code == 200, again.text

    # A recovery code works once.
    await login(client, manager)
    used = await client.post("/api/v1/auth/login/code", json={"code": recovery[0].lower()})
    assert used.status_code == 200 and used.json()["two_factor"]["recovery_codes_left"] == 9
    await login(client, manager)
    twice = await client.post("/api/v1/auth/login/code", json={"code": recovery[0]})
    assert twice.status_code == 401

    # Without the challenge cookie the code step times out.
    client.cookies.clear()
    late = await client.post("/api/v1/auth/login/code", json={"code": "123456"})
    assert late.status_code == 401 and late.json()["code"] == "challenge_expired"

    # The grace period ends: the agent (no 2FA) is held on set-up; the manager isn't.
    await sign_in(client, admin)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    moved = await client.put("/api/v1/settings/security", json={"two_factor_required_from": past})
    assert moved.status_code == 200, moved.text
    staff = {s["id"]: s for s in moved.json()["staff"]}
    assert staff[str(manager.id)]["enabled_at"] and staff[str(manager.id)]["trusted_devices"] == 1
    await sign_in(client, agent)
    held = await client.get("/api/v1/leads")
    assert held.status_code == 403 and held.json()["code"] == "two_factor_setup_required"
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["two_factor"]["setup_required"] is True
    assert (await client.post("/api/v1/auth/2fa/setup", json={})).status_code == 200
    await sign_in(client, admin)  # the deadline holds a Super Admin without 2FA too
    assert (await client.get("/api/v1/settings/security")).status_code == 403
    future = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    async with db_session_factory() as session:
        await session.execute(
            text(
                "UPDATE organizations SET settings = jsonb_set(coalesce(settings, '{}'::jsonb),"
                " '{security,two_factor_required_from}', to_jsonb(CAST(:at AS text)), true)"
                " WHERE id = :org"
            ),
            {"at": future, "org": admin.organization_id},
        )
        await session.commit()
    two_factor._deadlines.clear()  # noqa: SLF001

    # A Super Admin resets the manager's lost phone: sessions end, set-up starts again.
    await login(client, manager)
    signed = await client.post("/api/v1/auth/login/code", json={"code": recovery[1]})
    assert signed.status_code == 200
    manager_cookies = dict(client.cookies)
    await sign_in(client, admin)
    own = await client.post(f"/api/v1/settings/security/users/{admin.id}/reset-two-factor", json={})
    assert own.status_code == 422
    reset = await client.post(
        f"/api/v1/settings/security/users/{manager.id}/reset-two-factor", json={}
    )
    assert reset.status_code == 200, reset.text
    assert {s["id"]: s for s in reset.json()["staff"]}[str(manager.id)]["enabled_at"] is None
    client.cookies.clear()
    for name, value in manager_cookies.items():
        client.cookies.set(name, value)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await login(client, manager)).status_code == 200  # no code: it was reset

    # Only a Super Admin changes the deadline.
    await sign_in(client, admin)
    moved = await client.put("/api/v1/settings/security", json={"two_factor_required_from": future})
    assert moved.status_code == 200, moved.text
    await sign_in(client, manager)
    denied = await client.put(
        "/api/v1/settings/security", json={"two_factor_required_from": future}
    )
    assert denied.status_code == 403
    async with db_session_factory() as session:
        user = await session.scalar(select(User).where(User.id == manager.id))
        assert user.totp_secret is None and user.recovery_code_hashes == []


@pytest.mark.anyio
@pytest.mark.live_db
async def test_passports_and_birth_dates_are_encrypted(client, make_user, db_session_factory, key):  # noqa: ARG001
    admin = await make_user("super_admin")
    await sign_in(client, admin)
    prog = await programme(client)
    file = await open_file(client, prog["id"])
    added = await client.post(
        f"/api/v1/processing/files/{file['id']}/applicants",
        json={"full_name": "Nadia Client", "relationship": "spouse",
              "date_of_birth": "1990-04-02", "passport_number": "zx 998877"},
    )  # fmt: skip
    assert added.status_code == 201, added.text
    nadia = next(a for a in added.json()["applicants"] if a["full_name"] == "Nadia Client")
    assert (nadia["passport_number"], nadia["date_of_birth"]) == ("ZX 998877", "1990-04-02")
    async with db_session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT passport_number, date_of_birth, passport_hash FROM applicants "
                    f"WHERE id = '{nadia['id']}'"
                )
            )
        ).one()
        assert row[0].startswith(pii.TOKEN_PREFIX) and row[1].startswith(pii.TOKEN_PREFIX)
        assert row[2] == pii.passport_hash("ZX998877")

    # Search by passport number (exact, any spacing) finds the file.
    found = await client.get("/api/v1/processing/files", params={"search": "zx-998877"})
    assert file["id"] in [f["id"] for f in found.json()["items"]], found.text

    # Changes are audited without the values.
    changed = await client.patch(
        f"/api/v1/processing/applicants/{nadia['id']}", json={"passport_number": "ZX111222"}
    )
    assert changed.status_code == 200
    audit = await client.get(
        "/api/v1/audit-logs", params={"entity_type": "processing_file", "entity_id": file["id"]}
    )
    entry = next(r for r in audit.json()["items"] if r["action"] == "applicant_updated")
    assert "ZX111222" not in str(entry) and "ZX998877" not in str(entry)

    # Rows written before encryption are encrypted by the hourly job.
    async with db_session_factory() as session:
        await session.execute(
            update(Applicant.__table__)
            .where(Applicant.__table__.c.id == nadia["id"])
            .values(passport_number="OLD12345", date_of_birth="1980-01-01", passport_hash=None)
        )
        await session.commit()
        assert (await pii_backfill.run(session))["encrypted"] >= 1
        row = (
            await session.execute(
                text(
                    "SELECT passport_number, date_of_birth, passport_hash FROM applicants "
                    f"WHERE id = '{nadia['id']}'"
                )
            )
        ).one()
        assert row[0].startswith(pii.TOKEN_PREFIX) and row[2] == pii.passport_hash("OLD12345")
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    nadia = next(a for a in detail["applicants"] if a["id"] == nadia["id"])
    assert (nadia["passport_number"], nadia["date_of_birth"]) == ("OLD12345", "1980-01-01")

    # Exports are logged.
    assert (await client.get("/api/v1/leads/export")).status_code == 200
    logged = await client.get("/api/v1/audit-logs", params={"entity_type": "export"})
    assert "leads" in [r["entity_id"] for r in logged.json()["items"]], logged.text
