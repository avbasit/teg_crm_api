"""Partner commission on files: earned per TEG fee payment, approved, paid, clawed back."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import update

from app.models.leads import Lead
from app.models.partners import (
    AgreementAnnex,
    AgreementCommission,
    AgreementTemplate,
    Partner,
    PartnerAgreement,
    PartnerClientRegistration,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.models.processing import FilePayment, ProcessingFile
from app.services import processing_commission, processing_money
from app.services.intake_service import now_utc
from app.services.processing_commission import Terms, _fixed_share, add_business_days
from tests.test_processing_p1_api import sign_in
from tests.test_processing_p5_api import by_label, setup
from tests.test_processing_p5_api import fx as fx  # noqa: F401 - fixture


async def give_partner(factory, file: dict, program: dict) -> uuid.UUID:
    """The file's client is a partner's: Annex 1 v1 (10%) at registration, v2 (12%) now."""
    now = now_utc()
    async with factory() as session:
        pf = await session.get(ProcessingFile, uuid.UUID(file["id"]))
        org = pf.organization_id
        program_id = uuid.UUID(program["id"])
        tag = uuid.uuid4().hex[:6].upper()
        partner = Partner(organization_id=org, code=f"PC{tag}", legal_name=f"Partner {tag}")
        session.add(partner)
        await session.flush()
        engagement = PartnerEngagement(
            organization_id=org,
            partner_id=partner.id,
            engagement_type="b2b_collaborator",
            status="active",
            activated_at=now - timedelta(days=30),
        )
        template = AgreementTemplate(
            organization_id=org,
            engagement_type="b2b_collaborator",
            version=900 + int(uuid.uuid4().int % 90000),
            title="Test template",
            is_active=False,
        )
        session.add_all([engagement, template])
        await session.flush()
        session.add(PartnerEngagementProgram(engagement_id=engagement.id, program_id=program_id))
        agreement = PartnerAgreement(
            organization_id=org,
            engagement_id=engagement.id,
            template_id=template.id,
            reference=f"TEG-B2B-{tag}",
            status="active",
        )
        session.add(agreement)
        await session.flush()
        for version, status, days, rate in (
            (1, "superseded", 30, "10"),
            (2, "active", 1, "12"),
        ):
            annex = AgreementAnnex(
                organization_id=org,
                agreement_id=agreement.id,
                version=version,
                reason="original" if version == 1 else "rate_changed",
                status=status,
                effective_from=now - timedelta(days=days),
            )
            session.add(annex)
            await session.flush()
            session.add(
                AgreementCommission(
                    annex_id=annex.id,
                    program_id=program_id,
                    program_name=program["name"],
                    rate_type="percent",
                    rate_value=Decimal(rate),
                )
            )
        session.add(
            PartnerClientRegistration(
                organization_id=org,
                partner_id=partner.id,
                engagement_id=engagement.id,
                program_id=program_id,
                lead_id=pf.lead_id,
                client_name=pf.client_name,
                outcome="attributed",
                registered_at=now - timedelta(days=5),
                declaration_at=now - timedelta(days=5),
            )
        )
        await session.execute(
            update(Lead).where(Lead.id == pf.lead_id).values(partner_id=partner.id)
        )
        pf.partner_id = partner.id
        await session.commit()
        return partner.id


@pytest.mark.anyio
@pytest.mark.live_db
async def test_partner_commission_follows_teg_fee_payments(
    client, make_user, db_session_factory, fx
):
    admin = await make_user("super_admin")
    finance = await make_user("finance")
    manager = await make_user("case_manager")
    seller = await make_user("agent")
    prog, file = await setup(client, admin, seller, manager)
    partner_id = await give_partner(db_session_factory, file, prog)
    url = f"/api/v1/processing/files/{file['id']}/payments"

    await sign_in(client, finance)
    assert (await client.post("/api/v1/settings/exchange-rates/fetch", json={})).status_code == 200
    money = (await client.get(url)).json()
    terms = money["commission"]["terms"]
    # Clause 7.4: the Annex 1 in force when the client was registered (v1, 10%), not v2.
    assert terms["earns"] is True and terms["annex_version"] == 1, terms
    assert terms["text"] == "10% of each TEG fee payment"
    assert money["commission"]["items"] == []

    # A government fee payment earns nothing; the TEG fee instalment earns 10%.
    rows = by_label(money)
    day = processing_money.today()
    gov = await client.post(
        f"/api/v1/processing/payments/{rows['Government fee']['id']}/record",
        json={"paid_on": day.isoformat(), "method": "bank_transfer"},
    )
    assert gov.status_code == 200 and gov.json()["commission"]["items"] == []
    fee_id = rows["TEG fee instalment 1"]["id"]
    recorded = await client.post(
        f"/api/v1/processing/payments/{fee_id}/record",
        json={"paid_on": day.isoformat(), "method": "bank_transfer", "reference": "TT-1"},
    )
    assert recorded.status_code == 200, recorded.text
    money = recorded.json()
    [item] = money["commission"]["items"]
    assert item["kind"] == "earned" and item["status"] == "accrued"
    assert (item["amount"], item["currency"], item["rate_value"]) == ("500.00", "USD", "10.00")
    assert item["due_on"] == add_business_days(day, 15).isoformat()
    assert money["totals"]["commission_due"] == "1836.25"  # 500 USD x 3.6725
    assert money["totals"]["net_to_teg"] == "16526.25"  # 18,362.50 TEG fee less commission
    assert any("partner commission" in b for b in money["sign_off_blockers"])

    # Sales see payment status only; the case manager sees commission but can't settle it.
    await sign_in(client, seller)
    assert (await client.get(url)).json()["commission"] is None
    await sign_in(client, manager)
    seen = (await client.get(url)).json()
    assert seen["commission"]["items"][0]["amount"] == "500.00"
    assert seen["totals"]["net_to_teg"] is None
    denied = await client.post(f"/api/v1/processing/commissions/{item['id']}/approve", json={})
    assert denied.status_code == 403, denied.text

    # Undoing the payment takes the commission away; recording it again brings it back.
    await sign_in(client, finance)
    undone = await client.post(f"/api/v1/processing/payments/{fee_id}/unrecord", json={})
    assert undone.json()["commission"]["items"] == []
    again = await client.post(
        f"/api/v1/processing/payments/{fee_id}/record",
        json={"paid_on": day.isoformat(), "method": "bank_transfer"},
    )
    [item] = again.json()["commission"]["items"]

    # The partner sees it in the portal.
    async with db_session_factory() as session:
        earnings = await processing_commission.partner_earnings(session, partner_id)
    [earning] = earnings.items
    assert (earning.amount, earning.status, earning.instalment) == (
        Decimal("500.00"),
        "accrued",
        "TEG fee instalment 1",
    )
    assert earnings.totals[0].owed == Decimal("500.00")

    # Approve, then pay (not before approval).
    early = await client.post(
        f"/api/v1/processing/commissions/{item['id']}/paid",
        json={"paid_on": day.isoformat(), "method": "bank_transfer"},
    )
    assert early.status_code == 422 and early.json()["code"] == "not_approved"
    approved = await client.post(f"/api/v1/processing/commissions/{item['id']}/approve", json={})
    assert approved.json()["commission"]["items"][0]["status"] == "approved"
    queue = (await client.get("/api/v1/processing/commissions?view=approved")).json()
    assert item["id"] in {i["commission"]["id"] for i in queue["items"]}
    assert queue["counts"]["approved"] >= 1
    paid = await client.post(
        f"/api/v1/processing/commissions/{item['id']}/paid",
        json={"paid_on": day.isoformat(), "method": "bank_transfer", "reference": "PAY-77"},
    )
    assert paid.status_code == 200, paid.text
    money = paid.json()
    assert money["commission"]["items"][0]["status"] == "paid"
    assert money["totals"]["commission_paid"] == "1836.25"

    # A TEG fee refund claws back the matching 10%.
    asked = await client.post(
        f"{url[: -len('/payments')]}/refunds",
        json={
            "type": "teg_fee",
            "label": "Part refund",
            "amount": "1000",
            "currency": "USD",
            "reason": "Client withdrew a dependant",
            "refund_of_id": fee_id,
        },
    )
    assert asked.status_code == 200, asked.text
    refund_id = by_label(asked.json())["Part refund"]["id"]
    ok = await client.post(
        f"/api/v1/processing/payments/{refund_id}/decide", json={"approve": True}
    )
    assert ok.status_code == 200, ok.text
    refunded = await client.post(
        f"/api/v1/processing/payments/{refund_id}/record",
        json={"paid_on": day.isoformat(), "method": "bank_transfer"},
    )
    items = {i["kind"]: i for i in refunded.json()["commission"]["items"]}
    clawback = items["clawback"]
    assert (clawback["amount"], clawback["due_on"]) == ("-100.00", day.isoformat())

    # Finance reverses the clawback by hand; recalculating doesn't bring it back.
    no_reason = await client.post(
        f"/api/v1/processing/commissions/{clawback['id']}/reverse", json={"reason": ""}
    )
    assert no_reason.status_code == 422
    reversed_ = await client.post(
        f"/api/v1/processing/commissions/{clawback['id']}/reverse",
        json={"reason": "Deducted from the next payout instead"},
    )
    assert reversed_.status_code == 200, reversed_.text
    again = await client.post(
        f"/api/v1/processing/files/{file['id']}/commissions/recalculate", json={}
    )
    statuses = sorted(i["status"] for i in again.json()["commission"]["items"])
    assert statuses == ["paid", "reversed"], statuses
    async with db_session_factory() as session:
        earnings = await processing_commission.partner_earnings(session, partner_id)
    assert [e.status for e in earnings.items] == ["paid"]  # reversed rows stay internal


def _payment(amount: str, status: str, paid_on: date | None = None) -> FilePayment:
    return FilePayment(
        id=uuid.uuid4(),
        kind="charge",
        type="teg_fee",
        label="TEG fee",
        amount=Decimal(amount),
        currency="USD",
        status=status,
        paid_on=paid_on,
        created_at=now_utc(),
    )


def test_fixed_commission_is_split_across_teg_fee_payments():
    terms = Terms(
        partner_id=uuid.uuid4(),
        partner_name="P",
        rate_type="fixed",
        rate_value=Decimal("1000"),
        currency="USD",
    )
    rates = processing_money.Rates([])
    first = _payment("3000", "paid", date(2026, 12, 1))
    second = _payment("3000", "due")
    third = _payment("3000", "due")
    charges = [first, second, third]
    assert _fixed_share(terms, first, charges, Decimal(0), rates) == Decimal("333.33")
    second.status, second.paid_on = "paid", date(2026, 12, 2)
    assert _fixed_share(terms, second, charges, Decimal("333.33"), rates) == Decimal("333.33")
    third.status, third.paid_on = "paid", date(2026, 12, 3)
    # The last payment takes what rounding left, so the total is exactly the fixed amount.
    assert _fixed_share(terms, third, charges, Decimal("666.66"), rates) == Decimal("333.34")


def test_business_days_skip_the_weekend():
    friday = date(2026, 12, 18)
    assert add_business_days(friday, 1) == date(2026, 12, 21)  # Monday
    assert add_business_days(friday, 15) == date(2027, 1, 8)
