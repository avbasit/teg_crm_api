"""Processing P0: office time zones, processing roles, programme details and routes, alerts."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.errors import AppError
from app.models.business import Alert
from app.services import alert_service

PASSWORD = "Correct-Horse-42"
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
PROCESSING_ROLES = {
    "head_of_processing": 70,
    "finance": 60,
    "compliance_officer": 60,
    "case_manager": 30,
    "case_assistant": 15,
}


async def sign_in(client, user):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text


# --- Alert engine rules (no database) ---------------------------------------------------


def test_snooze_limits_and_reason():
    alert = Alert(phase="sla_red", fire_on=NOW.date())
    alert_service.snooze(alert, NOW + timedelta(days=3), NOW, max_days=3)
    assert alert.snoozed_until == NOW + timedelta(days=3)
    with pytest.raises(AppError, match="up to 3 days"):
        alert_service.snooze(alert, NOW + timedelta(days=3, minutes=1), NOW, max_days=3)
    with pytest.raises(AppError, match="reason"):
        alert_service.snooze(alert, NOW + timedelta(days=1), NOW, reason=" ", reason_required=True)
    with pytest.raises(AppError, match="future"):
        alert_service.snooze(alert, NOW, NOW)
    alert_service.snooze(alert, NOW + timedelta(hours=4), NOW, reason=" Client travelling ")
    assert alert.snooze_reason == "Client travelling"


def test_release_and_acknowledge():
    alert = Alert(phase="overdue", fire_on=NOW.date())
    recipient = uuid.uuid4()
    alert_service.release(alert, recipient, NOW)
    assert (alert.released_at, alert.recipient_user_id) == (NOW, recipient)
    alert_service.acknowledge(alert, NOW)
    assert alert.acknowledged_at == NOW


# --- Database -----------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.live_db
async def test_offices_have_time_zones(client, make_user):
    await sign_in(client, await make_user("administrator"))
    offices = {
        o["letter"]: o for o in (await client.get("/api/v1/settings/staff-locations")).json()
    }
    assert offices["M"]["name"] == "Mississauga"
    assert offices["M"]["timezone"] == "America/Toronto"
    assert offices["U"]["name"] == "UK"
    assert offices["U"]["timezone"] == "Europe/London"
    assert offices["D"]["timezone"] == "Asia/Dubai"

    bad = await client.patch(
        f"/api/v1/settings/staff-locations/{offices['U']['id']}", json={"timezone": "Mars/Base"}
    )
    assert bad.status_code == 422 and "timezone" in bad.text.lower()
    letter = next(c for c in "QWXYZ" if c not in offices)
    made = await client.post(
        "/api/v1/settings/staff-locations",
        json={
            "name": f"Office {uuid.uuid4().hex[:4]}",
            "letter": letter,
            "timezone": "Asia/Karachi",
        },
    )
    assert made.status_code == 201, made.text
    assert made.json()["timezone"] == "Asia/Karachi"


@pytest.mark.anyio
@pytest.mark.live_db
async def test_processing_roles_start_with_agent_rights(client, make_user, db_session_factory):
    await sign_in(client, await make_user("super_admin"))
    roles = {r["key"]: r for r in (await client.get("/api/v1/roles")).json()}
    for key, level in PROCESSING_ROLES.items():
        assert key in roles, key
        assert roles[key]["hierarchy_level"] == level
    async with db_session_factory() as session:
        rows = await session.execute(
            text(
                "SELECT r.key, count(*) FILTER (WHERE p.can_view) "
                "FROM roles r JOIN role_menu_permissions p ON p.role_id = r.id "
                "WHERE r.key = ANY(:keys) AND p.menu_key NOT LIKE 'processing%' "
                "AND p.menu_key NOT LIKE 'contracts%' "
                "AND p.menu_key NOT IN ('settings.processing_stages', "
                "'settings.document_checklists', 'settings.processing_alerts', "
                "'settings.fee_templates', 'settings.exchange_rates', "
                "'settings.security') "
                "GROUP BY r.key"
            ),
            {"keys": [*PROCESSING_ROLES, "agent"]},
        )
        visible = dict(rows.all())
    assert {visible[key] for key in PROCESSING_ROLES} == {visible["agent"]}

    # A processing user can sign in and works like an Agent for now.
    await sign_in(client, await make_user("case_manager"))
    me = (await client.get("/api/v1/auth/me")).json()
    assert "leads" in {m["key"] for m in me["menus"]}


@pytest.mark.anyio
@pytest.mark.live_db
async def test_programme_details_and_routes(client, make_user):
    await sign_in(client, await make_user("administrator"))
    code = f"P0_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs",
        json={"code": code, "name": f"Test CBI {code}", "category": "cbi",
              "agent_of_record_required": True, "min_passport_validity_months": 6},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    programme = made.json()
    assert (programme["category"], programme["agent_of_record_required"]) == ("cbi", True)
    assert programme["min_passport_validity_months"] == 6

    wrong = await client.patch(
        f"/api/v1/settings/programs/{programme['id']}", json={"category": "lottery"}
    )
    assert wrong.status_code == 422
    changed = await client.patch(
        f"/api/v1/settings/programs/{programme['id']}",
        json={"category": "rbi", "min_passport_validity_months": None},
    )
    assert changed.json()["category"] == "rbi"
    assert changed.json()["min_passport_validity_months"] is None

    routes = f"/api/v1/settings/programs/{programme['id']}/routes"
    donation = await client.post(
        routes, json={"name": "Donation", "minimum_investment": "200000", "currency": "USD"}
    )
    assert donation.status_code == 201, donation.text
    await client.post(routes, json={"name": "Real estate", "minimum_investment": "325000"})
    again = await client.post(routes, json={"name": "Donation"})
    assert again.status_code == 409
    bad = await client.post(routes, json={"name": "Bond", "currency": "JPY"})
    assert bad.status_code == 422

    listed = (await client.get(routes)).json()
    assert [(r["name"], r["minimum_investment"], r["currency"]) for r in listed] == [
        ("Donation", "200000.00", "USD"),
        ("Real estate", "325000.00", "USD"),
    ]
    off = await client.patch(
        f"/api/v1/settings/program-routes/{listed[1]['id']}",
        json={"is_active": False, "minimum_investment": "300000", "currency": "EUR"},
    )
    assert off.status_code == 200, off.text
    assert (off.json()["is_active"], off.json()["currency"]) == (False, "EUR")

    await sign_in(client, await make_user("agent"))
    assert (await client.post(routes, json={"name": "Agent route"})).status_code == 403
    assert (await client.get(routes)).status_code == 200


@pytest.mark.anyio
@pytest.mark.live_db
async def test_escalation_goes_to_an_active_manager_else_super_admins(
    make_user, db_session_factory
):
    await make_user("super_admin")
    boss = await make_user("sales_manager")
    owner = await make_user("agent", reports_to=boss)
    loner = await make_user("agent")
    away = await make_user("sales_manager", status="paused")
    left_behind = await make_user("agent", reports_to=away)
    async with db_session_factory() as session:
        assert await alert_service.escalation_target(session, owner.id) == boss.id
        assert await alert_service.escalation_target(session, loner.id) is None
        assert await alert_service.escalation_target(session, left_behind.id) is None
        org_id = owner.organization_id
        assert await alert_service.super_admin_id(session, org_id) is not None
