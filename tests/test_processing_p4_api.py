"""Processing P4: stage clock, alerts and escalation, snooze, At Risk, RFEs, email and push."""

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select, update

from app.integrations import email as email_module
from app.integrations import push as push_module
from app.models.identity import User
from app.models.logs import JobRun
from app.models.organization import Organization
from app.models.processing import FileActivity, FileDocument, ProcessingFile, PushSubscription
from app.services import processing_alerts, processing_rules
from app.services.intake_service import now_utc
from tests.test_processing_p1_api import make_lead, sign_in, won_status

DEFAULTS = {
    "sla_amber_pct": 80,
    "sla_red_pct": 100,
    "sla_hop_pct": 120,
    "sla_director_pct": 150,
    "docs_missing_cm_days": 7,
    "docs_missing_sales_days": 14,
    "doc_expiring_first_days": 30,
    "doc_expiring_second_days": 7,
    "doc_expired_hop": 1,
    "rfe_first_days": 7,
    "rfe_second_days": 2,
    "rfe_hop_days": 2,
    "idle_cm_days": 10,
    "idle_hop_days": 20,
    "snooze_max_days": 3,
    "payment_due_alert": 1,
    "payment_hop_days": 14,
}


async def programme(client, stages: list[dict], checklist: list[dict] | None = None) -> dict:
    code = f"P4_{uuid.uuid4().hex[:6].upper()}"
    made = await client.post(
        "/api/v1/settings/programs", json={"code": code, "name": f"Test {code}", "category": "cbi"}
    )
    assert made.status_code == 201, made.text
    prog = made.json()
    saved = await client.put(
        f"/api/v1/settings/processing-stages/{prog['id']}", json={"stages": stages}
    )
    assert saved.status_code == 200, saved.text
    if checklist:
        saved = await client.put(
            f"/api/v1/settings/document-checklists/{prog['id']}", json={"items": checklist}
        )
        assert saved.status_code == 200, saved.text
    return prog


async def open_file(client, program_id: str, owner=None, **body) -> dict:
    lead = await make_lead(client, program_id, won=await won_status(client))
    if owner is not None:
        moved = await client.patch(
            f"/api/v1/leads/{lead['id']}/owner", json={"owner_user_id": str(owner.id)}
        )
        assert moved.status_code == 200, moved.text
    opened = await client.post(f"/api/v1/leads/{lead['id']}/processing-files", json=body)
    assert opened.status_code == 201, opened.text
    return opened.json()


async def evaluate(factory, file_id: str):
    async with factory() as session:
        file = await session.get(ProcessingFile, uuid.UUID(file_id))
        org = await session.get(Organization, file.organization_id)
        done = await processing_alerts.evaluate(session, org, now_utc(), [file.id])
        await processing_alerts.deliver(session, done.raised)
        await session.commit()
        return done


async def set_stage_age(factory, file_id: str, days: float) -> None:
    async with factory() as session:
        await session.execute(
            update(ProcessingFile)
            .where(ProcessingFile.id == uuid.UUID(file_id))
            .values(stage_entered_at=now_utc() - timedelta(days=days))
        )
        await session.commit()


async def alerts(client, file_id: str | None = None) -> list[dict]:
    got = await client.get("/api/v1/me/alerts")
    assert got.status_code == 200, got.text
    return [a for a in got.json()["alerts"] if file_id is None or a["file_id"] == file_id]


def titles(rows: list[dict]) -> list[str]:
    return sorted(a["title"] for a in rows)


@pytest.mark.anyio
@pytest.mark.live_db
async def test_stage_clock_escalation_snooze_and_at_risk(client, make_user, db_session_factory):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    prog = await programme(
        client,
        [
            {"name": "Onboarding", "expected_days": 10, "expected_unit": "days"},
            {"name": "Documents", "expected_days": 14, "expected_unit": "weeks"},
        ],
    )
    editor = (await client.get(f"/api/v1/settings/processing-stages/{prog['id']}")).json()
    assert [s["expected_unit"] for s in editor["stages"]] == ["days", "weeks"]

    file = await open_file(client, prog["id"], case_manager_user_id=str(manager.id))
    assert file["clock"]["level"] == "green" and file["clock"]["expected_days"] == 10
    path = f"/api/v1/processing/files/{file['id']}"

    # 85% of the stage's time: amber to the case manager.
    await set_stage_age(db_session_factory, file["id"], 8.5)
    await evaluate(db_session_factory, file["id"])
    got = (await client.get(path)).json()
    assert got["clock"]["level"] == "amber" and got["clock"]["percent"] == 85
    await sign_in(client, manager)
    [amber] = await alerts(client, file["id"])
    assert amber["level"] == "amber" and amber["title"] == "Stage at 85% of its time"
    assert file["file_number"] in amber["body"] and not amber["escalated"]

    # 125%: red replaces amber; the Head of Processing is told.
    await set_stage_age(db_session_factory, file["id"], 12.5)
    await evaluate(db_session_factory, file["id"])
    [red] = await alerts(client, file["id"])
    assert red["level"] == "red" and red["title"] == "Stage overdue (125%)"
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    assert any(i["key"].startswith(f"pa:{red['id']}:") for i in bell)
    await sign_in(client, head)
    [escalated] = await alerts(client, file["id"])
    assert escalated["escalated"] and escalated["title"].startswith("Escalated: stage overdue")
    await sign_in(client, admin)
    assert await alerts(client, file["id"]) == []

    # 155%: the Super Admin too. Running again raises nothing new.
    await set_stage_age(db_session_factory, file["id"], 15.5)
    await evaluate(db_session_factory, file["id"])
    assert titles(await alerts(client, file["id"])) == [
        "Escalated to Super Admin: stage overdue (155%)"
    ]
    again = await evaluate(db_session_factory, file["id"])
    assert again.raised == []

    # At Risk: Super Admin, Admin and Head of Processing; not the case manager.
    risky = (await client.get("/api/v1/processing/at-risk")).json()
    mine = next(r for r in risky if r["file"]["id"] == file["id"])
    assert mine["level"] == "red" and "Onboarding at 155%" in mine["reasons"][0]["text"]
    await sign_in(client, manager)
    assert (await client.get("/api/v1/processing/at-risk")).status_code == 403

    # Snooze: up to 3 days, with a reason; logged on the file's timeline.
    [red] = await alerts(client, file["id"])
    snooze = f"/api/v1/me/alerts/{red['id']}/snooze"
    too_long = (now_utc() + timedelta(days=5)).isoformat()
    bad = await client.post(snooze, json={"until": too_long, "reason": "Waiting for the bank"})
    assert bad.status_code == 422 and bad.json()["code"] == "snooze_too_long"
    assert (await client.post(snooze, json={"until": too_long, "reason": ""})).status_code == 422
    until = (now_utc() + timedelta(days=2)).isoformat()
    ok = await client.post(snooze, json={"until": until, "reason": "Waiting for the bank"})
    assert ok.status_code == 204, ok.text
    [snoozed] = await alerts(client, file["id"])
    assert snoozed["snoozed_until"] and snoozed["snooze_reason"] == "Waiting for the bank"
    bell = (await client.get("/api/v1/notifications")).json()["items"]
    assert not any(i["key"].startswith(f"pa:{red['id']}:") for i in bell)
    timeline = (await client.get(f"{path}/timeline")).json()
    assert any(t["type"] == "alert_snoozed" for t in timeline)

    # Acknowledge: gone, and it stays gone while nothing new happens.
    await sign_in(client, head)
    [escalated] = await alerts(client, file["id"])
    done = await client.post(f"/api/v1/me/alerts/{escalated['id']}/acknowledge", json={})
    assert done.status_code == 204
    await evaluate(db_session_factory, file["id"])
    assert await alerts(client, file["id"]) == []

    # On hold (client): the clock pauses and the stage alerts are withdrawn.
    await sign_in(client, admin)
    held = await client.post(
        f"{path}/status", json={"status": "on_hold_client", "reason": "Travelling"}
    )
    assert held.status_code == 200, held.text
    assert held.json()["clock"]["level"] == "paused" and not held.json()["overdue"]
    await evaluate(db_session_factory, file["id"])
    assert await alerts(client, file["id"]) == []
    await sign_in(client, manager)
    assert await alerts(client, file["id"]) == []


@pytest.mark.anyio
@pytest.mark.live_db
async def test_alert_rules_settings(client, make_user):
    admin = await make_user("super_admin")
    manager = await make_user("case_manager")
    await sign_in(client, admin)
    path = "/api/v1/settings/processing-alerts"
    try:
        assert (await client.get(path)).json() == DEFAULTS
        bad = await client.put(path, json={**DEFAULTS, "sla_red_pct": 70})
        assert bad.status_code == 422 and bad.json()["code"] == "sla_order"
        bad = await client.put(path, json={**DEFAULTS, "snooze_max_days": None})
        assert bad.status_code == 422 and bad.json()["code"] == "snooze_max_required"
        saved = await client.put(path, json={**DEFAULTS, "idle_cm_days": None})
        assert saved.status_code == 200 and saved.json()["idle_cm_days"] is None
        assert (await client.get(path)).json()["idle_cm_days"] is None
        await sign_in(client, manager)
        assert (await client.put(path, json=DEFAULTS)).status_code == 403
    finally:
        await sign_in(client, admin)
        assert (await client.put(path, json=DEFAULTS)).status_code == 200


@pytest.mark.anyio
@pytest.mark.live_db
async def test_documents_rfes_inactivity_email_and_push(
    client, make_user, db_session_factory, monkeypatch
):
    admin = await make_user("super_admin")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    seller = await make_user("agent")
    fake_push = push_module.FakePush()
    fake_email = email_module.FakeEmail()
    push_module.use_push(fake_push)
    email_module.use_email(fake_email)
    monkeypatch.setattr(processing_alerts, "email_configured", lambda: True)
    try:
        await sign_in(client, admin)
        prog = await programme(
            client,
            [{"name": "Documents"}, {"name": "Submitted"}],
            [
                {"name": "Passport", "applies_to": "everyone", "is_passport": True},
                {"name": "Investment form", "applies_to": "file"},
            ],
        )
        file = await open_file(client, prog["id"], seller, case_manager_user_id=str(manager.id))
        file_id = uuid.UUID(file["id"])
        async with db_session_factory() as session:
            await session.execute(
                update(User).where(User.id == manager.id).values(email="cm@example.com")
            )
            await session.commit()
        today = processing_rules.local_date(now_utc())

        # The case manager turns on alert emails and notifications on one phone.
        await sign_in(client, manager)
        settings = await client.put("/api/v1/me/alert-settings", json={"email": True})
        assert settings.status_code == 200 and settings.json()["email"] is True
        endpoint = f"https://push.example/{uuid.uuid4().hex}"
        sub = await client.post(
            "/api/v1/me/push-subscriptions",
            json={"endpoint": endpoint, "p256dh": "p" * 20, "auth": "a" * 10},
        )
        assert sub.status_code == 200 and sub.json()["push_devices"] == 1, sub.text

        # An RFE due in 5 days: logged (info) and amber at once, by email and push.
        logged = await client.post(
            f"/api/v1/processing/files/{file['id']}/queries",
            json={
                "received_on": today.isoformat(),
                "description": "Source of funds for the second transfer",
                "response_due_on": (today + timedelta(days=5)).isoformat(),
            },
        )
        assert logged.status_code == 201, logged.text
        [query] = logged.json()["queries"]
        assert query["days_left"] == 5
        assert titles(await alerts(client, file["id"])) == [
            "Authority query due in 5 days",
            "Authority query logged",
        ]
        assert {p["title"] for e, p in fake_push.sent if e == endpoint} >= {
            "Authority query logged",
            "Authority query due in 5 days",
        }
        assert any(m.to == "cm@example.com" for m in fake_email.sent)
        bad = await client.post(
            f"/api/v1/processing/files/{file['id']}/queries",
            json={
                "received_on": today.isoformat(),
                "description": "x",
                "response_due_on": (today - timedelta(days=1)).isoformat(),
            },
        )
        assert bad.status_code == 422

        # Due tomorrow: red, and the Head of Processing is told.
        moved = await client.patch(
            f"/api/v1/processing/queries/{query['id']}",
            json={"response_due_on": (today + timedelta(days=1)).isoformat()},
        )
        assert moved.status_code == 200, moved.text
        assert "Authority query due in 1 day" in titles(await alerts(client, file["id"]))
        await sign_in(client, head)
        assert titles(await alerts(client, file["id"])) == [
            "Escalated: authority query due in 1 day, not answered"
        ]

        # Answered: every RFE alert clears.
        await sign_in(client, manager)
        answered = await client.patch(
            f"/api/v1/processing/queries/{query['id']}",
            json={"responded_on": today.isoformat(), "outcome": "Bank letter sent"},
        )
        assert answered.status_code == 200, answered.text
        assert answered.json()["queries"][0]["days_left"] is None
        assert await alerts(client, file["id"]) == []
        await sign_in(client, head)
        assert await alerts(client, file["id"]) == []
        timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
        assert {"rfe_logged", "rfe_answered"} <= {t["type"] for t in timeline}

        # Required documents missing for 8 days, then 15 (the sales owner is told).
        async with db_session_factory() as session:
            await session.execute(
                update(FileDocument)
                .where(FileDocument.file_id == file_id)
                .values(created_at=now_utc() - timedelta(days=8))
            )
            await session.commit()
        await evaluate(db_session_factory, file["id"])
        await sign_in(client, manager)
        assert titles(await alerts(client, file["id"])) == [
            "2 required documents missing for 7 days+"
        ]
        async with db_session_factory() as session:
            await session.execute(
                update(FileDocument)
                .where(FileDocument.file_id == file_id)
                .values(created_at=now_utc() - timedelta(days=15))
            )
            await session.commit()
        await evaluate(db_session_factory, file["id"])
        await sign_in(client, seller)
        assert titles(await alerts(client, file["id"])) == [
            "Escalated: 2 required documents missing for 14 days+"
        ]

        # A passport expiring in 20 days (amber), then expired and not submitted (HoP told).
        async def expires(on: date) -> None:
            async with db_session_factory() as session:
                await session.execute(
                    update(FileDocument)
                    .where(FileDocument.file_id == file_id, FileDocument.name == "Passport")
                    .values(expires_on=on)
                )
                await session.commit()
            await evaluate(db_session_factory, file["id"])

        await expires(today + timedelta(days=20))
        await sign_in(client, manager)
        assert "Passport expires in 20 days" in titles(await alerts(client, file["id"]))
        await expires(today - timedelta(days=1))
        assert "Passport has expired" in titles(await alerts(client, file["id"]))
        assert "Passport expires in 20 days" not in titles(await alerts(client, file["id"]))
        await sign_in(client, head)
        assert titles(await alerts(client, file["id"])) == ["Escalated: Passport has expired"]

        # No activity for 11 days: the case manager; the phone is gone, so it is forgotten.
        fake_push.gone.add(endpoint)
        async with db_session_factory() as session:
            old = now_utc() - timedelta(days=11)
            await session.execute(
                update(FileActivity).where(FileActivity.file_id == file_id).values(occurred_at=old)
            )
            await session.execute(
                update(ProcessingFile).where(ProcessingFile.id == file_id).values(opened_at=old)
            )
            await session.commit()
        await evaluate(db_session_factory, file["id"])
        await sign_in(client, manager)
        assert "No activity for 11 days" in titles(await alerts(client, file["id"]))
        async with db_session_factory() as session:
            assert (
                await session.scalar(
                    select(PushSubscription).where(PushSubscription.endpoint == endpoint)
                )
                is None
            )
        assert (await client.get("/api/v1/me/alert-settings")).json()["push_devices"] == 0

        # The hourly job runs for every organisation and records its run.
        async with db_session_factory() as session:
            results = await processing_alerts.run_job(session)
            assert results
            run = await session.scalar(
                select(JobRun)
                .where(JobRun.job_name == "processing_alerts")
                .order_by(JobRun.id.desc())
            )
            assert run is not None and run.status == "succeeded"
    finally:
        push_module.use_push(None)
        email_module.use_email(None)
