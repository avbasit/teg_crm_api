"""Days and hours follow the user's computer (X-Timezone), else the organisation's timezone."""

import pytest

from app.core.viewer_time import set_viewer_timezone, timezone_for, valid_timezone


class Org:
    timezone = "Asia/Dubai"


def test_valid_timezones_only():
    assert valid_timezone("Asia/Karachi") == "Asia/Karachi"
    assert valid_timezone("UTC") == "UTC"
    for bad in (None, "", "Mars/Olympus", "../etc/passwd", "PKT", "x" * 80):
        assert valid_timezone(bad) is None


def test_viewer_first_then_organisation():
    set_viewer_timezone("Europe/London")
    assert timezone_for(Org()) == "Europe/London"
    set_viewer_timezone("Not/AZone")
    assert timezone_for(Org()) == "Asia/Dubai"
    set_viewer_timezone(None)
    assert timezone_for(None) == "Asia/Dubai"


@pytest.mark.anyio
@pytest.mark.live_db
async def test_dashboard_uses_the_browsers_timezone(client, make_user):
    user = await make_user("agent")
    login = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": "Correct-Horse-42"}
    )
    assert login.status_code == 200
    karachi = await client.get("/api/v1/dashboard/summary", headers={"X-Timezone": "Asia/Karachi"})
    assert karachi.status_code == 200 and karachi.json()["timezone"] == "Asia/Karachi"
    fallback = await client.get("/api/v1/dashboard/summary", headers={"X-Timezone": "Nope/Nope"})
    assert fallback.json()["timezone"] == "Asia/Dubai"
    report = await client.get(
        "/api/v1/reports/pipeline", headers={"X-Timezone": "America/New_York"}
    )
    assert report.status_code == 200, report.text
    assert report.json()["period"]["timezone"] == "America/New_York"
