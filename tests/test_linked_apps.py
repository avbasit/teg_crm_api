"""One sign-in for TEG's apps: the CRM and calculators.tegconsultancy.com share the session.

Run against a database with ``RUN_DB_TESTS=1``; every test is rolled back (see conftest).
"""

import pytest

from app.core.config import get_settings

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PASSWORD = "Correct-Horse-42"
CRM = "https://crm.tegconsultancy.com"
CALCULATORS = "https://calculators.tegconsultancy.com"


def session_cookies(response) -> list[str]:
    return [h for h in response.headers.get_list("set-cookie") if h.startswith("teg_session=")]


def token_of(response) -> str:
    """The new session token (the test client won't store a .tegconsultancy.com cookie)."""
    live = [c for c in session_cookies(response) if "Max-Age=0" not in c]
    return live[0].split(";", 1)[0].removeprefix("teg_session=")


async def login(client, user, origin: str | None):
    headers = {"Origin": origin} if origin else {}
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": user.username, "password": PASSWORD},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response


async def test_sign_in_on_tegs_domain_shares_the_cookie(client, make_user):
    user = await make_user("agent")
    shared = session_cookies(await login(client, user, CRM))
    live = [c for c in shared if "Max-Age=0" not in c]
    cleared = [c for c in shared if "Max-Age=0" in c]
    assert len(live) == 1 and "Domain=.tegconsultancy.com" in live[0]
    assert "HttpOnly" in live[0] and "SameSite=lax" in live[0]
    assert ("Secure" in live[0]) == get_settings().secure_cookies  # off only in local dev
    assert len(cleared) == 1 and "Domain=" not in cleared[0]  # the old host-only cookie goes

    elsewhere = session_cookies(await login(client, user, "https://tegcrm.vercel.app"))
    assert len(elsewhere) == 1 and "Domain=" not in elsewhere[0]  # browser would reject it
    lookalike = session_cookies(await login(client, user, "https://eviltegconsultancy.com"))
    assert "Domain=" not in lookalike[0]


async def test_calculators_can_check_the_sign_in_and_sign_out(client, make_user):
    user = await make_user("agent")
    token = token_of(await login(client, user, CRM))
    client.cookies.clear()
    cookie = {"Cookie": f"teg_session={token}"}

    me = await client.get("/api/v1/auth/me", headers={"Origin": CALCULATORS, **cookie})
    assert me.status_code == 200 and me.json()["user"]["username"] == user.username
    assert me.headers["access-control-allow-origin"] == CALCULATORS
    assert me.headers["access-control-allow-credentials"] == "true"

    signed_out = await client.get("/api/v1/auth/me", headers={"Origin": CALCULATORS})
    assert signed_out.status_code == 401  # readable by the calculators page too
    assert signed_out.headers["access-control-allow-origin"] == CALCULATORS

    preflight = await client.options(
        "/api/v1/auth/logout",
        headers={"Origin": CALCULATORS, "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == CALCULATORS

    evil = {"Origin": "https://evil.example", **cookie}
    stranger = await client.get("/api/v1/auth/me", headers=evil)
    assert "access-control-allow-origin" not in stranger.headers
    other_route = await client.get("/api/v1/leads", headers={"Origin": CALCULATORS, **cookie})
    assert "access-control-allow-origin" not in other_route.headers  # only /auth/me, /auth/logout

    out = await client.post(
        "/api/v1/auth/logout", json={}, headers={"Origin": CALCULATORS, **cookie}
    )
    assert out.status_code == 204
    cleared = session_cookies(out)
    assert any("Domain=.tegconsultancy.com" in c for c in cleared)  # signed out of both apps
    assert any("Domain=" not in c for c in cleared)
    again = await client.get("/api/v1/auth/me", headers=cookie)
    assert again.status_code == 401


async def test_existing_crm_sign_ins_move_to_the_shared_cookie(client, make_user):
    user = await make_user("agent")
    token = token_of(await login(client, user, None))  # an older host-only sign-in
    me = await client.get("/api/v1/auth/me", headers={"Referer": f"{CRM}/dashboard"})
    assert me.status_code == 200
    assert any("Domain=.tegconsultancy.com" in c and token in c for c in session_cookies(me))
    plain = await client.get("/api/v1/auth/me")  # no TEG page address: nothing re-issued
    assert session_cookies(plain) == []
