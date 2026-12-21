"""Processing P5: fee templates, payments, gates, refunds, exchange rates, sign-off, alerts."""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.integrations import fx as fx_module
from app.models.business import Alert
from app.services import processing_money
from tests.test_processing_p1_api import sign_in
from tests.test_processing_p3_api import drive  # noqa: F401 - fixture
from tests.test_processing_p4_api import evaluate, open_file, programme

STAGES = [{"name": "Onboarding"}, {"name": "Document collection"}, {"name": "Submitted"}]


@pytest.fixture
def fx():
    fake = fx_module.FakeFx()
    fx_module.use_fx(fake)
    yield fake
    fx_module.use_fx(None)


def by_label(money: dict) -> dict[str, dict]:
    return {p["label"]: p for p in money["payments"]}


async def stage_id(client, file_id: str, name: str) -> str:
    detail = (await client.get(f"/api/v1/processing/files/{file_id}")).json()
    return next(s["id"] for s in detail["stages"] if s["name"] == name)


async def move(client, file_id: str, name: str, **body):
    return await client.post(
        f"/api/v1/processing/files/{file_id}/stage",
        json={"to_stage_id": await stage_id(client, file_id, name), **body},
    )


async def setup(client, admin, seller, manager) -> tuple[dict, dict]:
    await sign_in(client, admin)
    prog = await programme(client, STAGES)
    bad = await client.put(
        f"/api/v1/settings/fee-templates/{prog['id']}",
        json={
            "items": [
                {
                    "type": "teg_fee",
                    "label": "X",
                    "amount": 1,
                    "currency": "USD",
                    "before_stage": "Nowhere",
                }
            ]
        },
    )
    assert bad.status_code == 422 and bad.json()["code"] == "unknown_stage", bad.text
    saved = await client.put(
        f"/api/v1/settings/fee-templates/{prog['id']}",
        json={
            "items": [
                {
                    "type": "teg_fee",
                    "label": "TEG fee instalment 1",
                    "amount": "5000",
                    "currency": "USD",
                    "due_days": 0,
                    "before_stage": "document collection",
                },
                {
                    "type": "government_fee",
                    "label": "Government fee",
                    "amount": 10000,
                    "currency": "USD",
                    "due_days": 30,
                    "before_stage": "Submitted",
                },
                {
                    "type": "due_diligence_fee",
                    "label": "Due diligence",
                    "amount": 7500,
                    "currency": "AED",
                },
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    template = saved.json()
    assert [i["before_stage"] for i in template["items"]] == [
        "Document collection",
        "Submitted",
        None,
    ]
    assert template["stages"] == ["Onboarding", "Document collection", "Submitted"]
    summary = await client.get("/api/v1/settings/fee-templates")
    assert next(s for s in summary.json() if s["program"]["id"] == prog["id"])["item_count"] == 3
    file = await open_file(client, prog["id"], seller, case_manager_user_id=str(manager.id))
    return prog, file


@pytest.mark.anyio
@pytest.mark.live_db
async def test_payments_gates_refunds_and_sign_off(client, make_user, fx):
    admin = await make_user("super_admin")
    finance = await make_user("finance")
    manager = await make_user("case_manager")
    seller = await make_user("agent")
    _prog, file = await setup(client, admin, seller, manager)
    url = f"/api/v1/processing/files/{file['id']}/payments"

    # The new file got the fee template; without rates USD is left out of the totals.
    money = (await client.get(url)).json()
    rows = by_label(money)
    assert set(rows) == {"TEG fee instalment 1", "Government fee", "Due diligence"}
    assert all(p["status"] == "due" and p["from_template"] for p in rows.values())
    assert money["totals"]["missing_rates"] == ["USD"]
    assert money["totals"]["contracted"] == "7500.00"
    assert money["template_items_available"] == 0

    # Finance fetches today's rates.
    await sign_in(client, finance)
    rates = await client.post("/api/v1/settings/exchange-rates/fetch", json={})
    assert rates.status_code == 200, rates.text
    assert {r["currency"] for r in rates.json()["latest"]} == {"USD", "GBP", "EUR", "PKR", "CAD"}
    assert rates.json()["last_fetch_ok"] is True
    money = (await client.get(url)).json()
    assert money["totals"]["contracted"] == "62587.50"  # 15,000 USD x 3.6725 + 7,500 AED
    assert money["totals"]["missing_rates"] == []
    assert money["allowed"] == {"amounts": True, "edit": True, "delete": True, "approve": True}

    # Payment gate: the case manager can't enter Document collection before instalment 1.
    await sign_in(client, manager)
    blocked = await move(client, file["id"], "Document collection")
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["code"] == "payment_gate"
    assert "needs payment first: TEG fee instalment 1" in blocked.json()["detail"]
    mine = (await client.get(url)).json()
    assert mine["allowed"]["amounts"] is True and mine["allowed"]["edit"] is False
    assert mine["totals"]["net_to_teg"] is None
    denied = await client.post(
        f"/api/v1/processing/payments/{rows['TEG fee instalment 1']['id']}/record",
        json={"paid_on": str(processing_money.today()), "method": "bank_transfer"},
    )
    assert denied.status_code == 403

    await sign_in(client, finance)
    future = await client.post(
        f"/api/v1/processing/payments/{rows['TEG fee instalment 1']['id']}/record",
        json={"paid_on": str(processing_money.today() + timedelta(days=1)), "method": "card"},
    )
    assert future.status_code == 422
    paid = await client.post(
        f"/api/v1/processing/payments/{rows['TEG fee instalment 1']['id']}/record",
        json={
            "paid_on": str(processing_money.today()),
            "method": "bank_transfer",
            "reference": "TT-1",
        },
    )
    assert paid.status_code == 200, paid.text
    assert by_label(paid.json())["TEG fee instalment 1"]["status"] == "paid"
    assert paid.json()["totals"]["received"] == "18362.50"

    await sign_in(client, manager)
    assert (await move(client, file["id"], "Document collection")).status_code == 200
    # Submitted waits for the government fee; a Super Admin overrides with a reason.
    assert (await move(client, file["id"], "Submitted")).status_code == 422
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    assert detail["payment_gates"] == [{"stage": "Submitted", "payments": ["Government fee"]}]
    assert detail["allowed"]["override_payments"] is False
    await sign_in(client, admin)
    detail = (await client.get(f"/api/v1/processing/files/{file['id']}")).json()
    assert detail["allowed"]["override_payments"] is True
    need = await move(client, file["id"], "Submitted")
    assert need.json()["code"] == "override_reason_required"
    over = await move(client, file["id"], "Submitted", override_reason="Client paid the authority")
    assert over.status_code == 200, over.text

    # The seller sees only the payment status.
    await sign_in(client, seller)
    status = (await client.get(url)).json()
    assert status["allowed"]["amounts"] is False and status["payments"] == []
    assert status["totals"] is None
    assert status["progress"] == {
        "total": 3,
        "paid": 1,
        "due": 2,
        "overdue": 0,
        "next_due_on": str(processing_money.today() + timedelta(days=30)),
        "refunds_pending": 0,
    }
    assert (
        await client.post(
            url, json={"type": "escrow", "label": "Escrow", "amount": 1, "currency": "USD"}
        )
    ).status_code == 403

    # Refund: requested, rejected without a note refused, approved by Finance, paid.
    await sign_in(client, admin)
    asked = await client.post(
        f"/api/v1/processing/files/{file['id']}/refunds",
        json={
            "type": "teg_fee",
            "label": "Part refund of instalment 1",
            "amount": 1000,
            "currency": "USD",
            "reason": "Fee reduced after review",
            "refund_of_id": rows["TEG fee instalment 1"]["id"],
        },
    )
    assert asked.status_code == 200, asked.text
    refund = by_label(asked.json())["Part refund of instalment 1"]
    assert refund["status"] == "requested" and refund["kind"] == "refund"
    await sign_in(client, manager)
    no = await client.post(
        f"/api/v1/processing/payments/{refund['id']}/decide", json={"approve": True}
    )
    assert no.status_code == 403
    await sign_in(client, finance)
    bare = await client.post(
        f"/api/v1/processing/payments/{refund['id']}/decide", json={"approve": False}
    )
    assert bare.json()["code"] == "note_required"
    ok = await client.post(
        f"/api/v1/processing/payments/{refund['id']}/decide", json={"approve": True}
    )
    assert by_label(ok.json())["Part refund of instalment 1"]["status"] == "approved"
    out = await client.post(
        f"/api/v1/processing/payments/{refund['id']}/record",
        json={"paid_on": str(processing_money.today()), "method": "bank_transfer"},
    )
    totals = out.json()["totals"]
    assert totals["refunded"] == "3672.50"
    assert totals["net_to_teg"] == "14690.00"

    # Sign-off waits for the rest; waive the due diligence, record the government fee.
    blocked = await client.post(
        f"/api/v1/processing/files/{file['id']}/finance-sign-off", json={"signed": True}
    )
    assert blocked.json()["code"] == "cannot_sign_off"
    waived = await client.post(
        f"/api/v1/processing/payments/{rows['Due diligence']['id']}/waive",
        json={"reason": "Included in the government fee"},
    )
    assert by_label(waived.json())["Due diligence"]["status"] == "waived"
    await client.post(
        f"/api/v1/processing/payments/{rows['Government fee']['id']}/record",
        json={"paid_on": str(processing_money.today()), "method": "online"},
    )
    signed = await client.post(
        f"/api/v1/processing/files/{file['id']}/finance-sign-off", json={"signed": True}
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["signed_off_by"]["id"] == str(finance.id)
    assert signed.json()["sign_off_blockers"] == []
    locked = await client.post(
        url, json={"type": "escrow", "label": "Escrow", "amount": 1, "currency": "USD"}
    )
    assert locked.json()["code"] == "signed_off"
    undone = await client.post(
        f"/api/v1/processing/files/{file['id']}/finance-sign-off", json={"signed": False}
    )
    assert undone.json()["signed_off_at"] is None

    # The Payments page lists the received ones; the timeline shows no amounts.
    page = await client.get("/api/v1/processing/payments", params={"view": "received"})
    assert page.status_code == 200, page.text
    assert page.json()["counts"]["received"] >= 3
    timeline = (await client.get(f"/api/v1/processing/files/{file['id']}/timeline")).json()
    recorded = [e for e in timeline if e["type"] == "payment_recorded"]
    assert recorded and "amount" not in recorded[0]["meta"]
    assert {"refund_approved", "finance_signed_off", "payment_waived"} <= {
        e["type"] for e in timeline
    }

    # A rate set by hand wins; future days are refused; the fetch doesn't overwrite it.
    today = processing_money.today()
    future_rate = await client.put(
        "/api/v1/settings/exchange-rates",
        json={"day": str(today + timedelta(days=1)), "currency": "USD", "aed_per_unit": 3.7},
    )
    assert future_rate.status_code == 422
    manual = await client.put(
        "/api/v1/settings/exchange-rates",
        json={"day": str(today), "currency": "USD", "aed_per_unit": "3.70"},
    )
    assert manual.status_code == 200, manual.text
    usd = next(r for r in manual.json()["latest"] if r["currency"] == "USD")
    assert usd["source"] == "manual" and Decimal(usd["aed_per_unit"]) == Decimal("3.7")
    again = await client.post("/api/v1/settings/exchange-rates/fetch", json={})
    usd = next(r for r in again.json()["latest"] if r["currency"] == "USD")
    assert usd["source"] == "manual"
    await sign_in(client, manager)
    assert (await client.get("/api/v1/settings/exchange-rates")).status_code == 403


@pytest.mark.anyio
@pytest.mark.live_db
async def test_overdue_payment_alerts_and_proof(client, make_user, db_session_factory, fx, drive):  # noqa: F811
    admin = await make_user("super_admin")
    finance = await make_user("finance")
    head = await make_user("head_of_processing")
    manager = await make_user("case_manager")
    seller = await make_user("agent")
    _prog, file = await setup(client, admin, seller, manager)
    money = (await client.get(f"/api/v1/processing/files/{file['id']}/payments")).json()
    fee = by_label(money)["Government fee"]

    # Finance lifts the gate on the first instalment, so the case manager can move on.
    await sign_in(client, manager)
    first = by_label(money)["TEG fee instalment 1"]
    assert (await move(client, file["id"], "Document collection")).status_code == 422
    denied = await client.post(
        f"/api/v1/processing/payments/{first['id']}/lift-gate", json={"reason": "x"}
    )
    assert denied.status_code == 403
    await sign_in(client, finance)
    lifted = await client.post(
        f"/api/v1/processing/payments/{first['id']}/lift-gate",
        json={"reason": "Client is paying by instalments, agreed with the director"},
    )
    assert by_label(lifted.json())["TEG fee instalment 1"]["before_stage"] is None
    await sign_in(client, manager)
    assert (await move(client, file["id"], "Document collection")).status_code == 200
    await sign_in(client, admin)

    # Due 15 days ago: Finance and the seller hear on the due date, Heads after 14 days.
    moved = await client.patch(
        f"/api/v1/processing/payments/{fee['id']}",
        json={"due_on": str(processing_money.today() - timedelta(days=15))},
    )
    assert moved.status_code == 200, moved.text
    assert by_label(moved.json())["Government fee"]["overdue"] is True
    await evaluate(db_session_factory, file["id"])
    async with db_session_factory() as session:
        open_alerts = (
            await session.scalars(
                select(Alert).where(
                    Alert.subject_id == uuid.UUID(file["id"]),
                    Alert.alert_key.like(f"pay:{fee['id']}%"),
                    Alert.cancelled_at.is_(None),
                )
            )
        ).all()
    who = {(a.recipient_user_id, a.level) for a in open_alerts}
    assert (finance.id, "amber") in who and (seller.id, "amber") in who
    assert (head.id, "red") in who
    assert all(a.link.endswith("?tab=payments") for a in open_alerts)

    # Recording it withdraws the alerts at once; the proof goes to Drive.
    await sign_in(client, finance)
    await client.post(
        f"/api/v1/processing/payments/{fee['id']}/record",
        json={"paid_on": str(processing_money.today()), "method": "bank_transfer"},
    )
    async with db_session_factory() as session:
        still = (
            await session.scalars(
                select(Alert).where(
                    Alert.alert_key.like(f"pay:{fee['id']}%"), Alert.cancelled_at.is_(None)
                )
            )
        ).all()
    assert still == []
    ticket = await client.post(
        f"/api/v1/processing/payments/{fee['id']}/proof",
        json={"file_name": "receipt.pdf", "mime_type": "application/pdf", "size_bytes": 9},
    )
    assert ticket.status_code == 200, ticket.text
    stored = drive.receive(
        "fake-drive://" + ticket.json()["upload_url"].rsplit("/", 1)[1], b"%PDF-1 ok"
    )
    done = await client.post(
        "/api/v1/processing/payments/proof/complete",
        json={"payment_id": fee["id"], "drive_file_id": stored.id},
    )
    assert done.status_code == 200, done.text
    assert by_label(done.json())["Government fee"]["proof"]["file_name"] == "receipt.pdf"
    got = await client.get(f"/api/v1/processing/payments/{fee['id']}/proof")
    assert got.status_code == 200 and got.content == b"%PDF-1 ok"
    assert drive.folders[drive.files[stored.id][0].parents[0]][0] == "Payments"
