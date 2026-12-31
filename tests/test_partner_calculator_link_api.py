"""Partner Portal "Open calculators": the signed 60-second link (format set by teg_calculators)."""

import base64
import hashlib
import hmac
import json
import uuid

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.live_db]

PARTNER_PASSWORD = "Partner-Pass-2026"
SECRET = "test-partner-link-secret-0123456789abcdef"
CALCULATORS = "https://calculators.example.com"


@pytest.fixture
def link_settings():
    from app.core.config import get_settings

    config = get_settings()
    saved = config.partner_link_secret, config.calculators_url
    config.partner_link_secret, config.calculators_url = SECRET, CALCULATORS
    yield
    config.partner_link_secret, config.calculators_url = saved


@pytest.fixture
async def make_partner(db_session_factory):
    """A partner with one login and engagements in the given statuses."""
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.models import Organization, Partner, PartnerEngagement, PartnerUser

    async def make(*, status="active", engagement_statuses=("active",)):
        async with db_session_factory() as session:
            org = await session.scalar(select(Organization).where(Organization.slug == "teg"))
            partner = Partner(
                organization_id=org.id,
                code=f"P-C{uuid.uuid4().hex[:5]}",
                partner_type="company",
                legal_name=f"Partner {uuid.uuid4().hex[:4]}",
                status=status,
                address={},
            )
            session.add(partner)
            await session.flush()
            user = PartnerUser(
                organization_id=org.id,
                partner_id=partner.id,
                email=f"c{uuid.uuid4().hex[:8]}@example.com",
                password_hash=hash_password(PARTNER_PASSWORD),
                status="active",
            )
            session.add(user)
            types = ("b2b_collaborator", "submission_agent")
            for engagement_type, engagement_status in zip(types, engagement_statuses, strict=False):
                session.add(
                    PartnerEngagement(
                        organization_id=org.id,
                        partner_id=partner.id,
                        engagement_type=engagement_type,
                        status=engagement_status,
                    )
                )
            await session.commit()
            return {"user_id": str(user.id), "email": user.email}

    return make


async def sign_in(client, partner):
    client.cookies.clear()
    r = await client.post(
        "/api/v1/partner/auth/login", json={"email": partner["email"], "password": PARTNER_PASSWORD}
    )
    assert r.status_code == 200, r.text


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


async def test_active_partner_gets_a_link_the_calculators_can_verify(
    client, db_session_factory, make_partner, link_settings
):
    from sqlalchemy import select

    from app.models import AuditLog
    from app.models.partners import PartnerSession

    partner = await make_partner(engagement_statuses=("active", "terminated"))
    await sign_in(client, partner)
    r = await client.post("/api/v1/partner/calculator-link", json={})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    prefix = f"{CALCULATORS}/partner/enter#t="
    assert url.startswith(prefix)
    body, sig = url.removeprefix(prefix).split(".")
    assert "=" not in body and "=" not in sig  # unpadded base64url
    expected = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest()
    assert hmac.compare_digest(_unb64(sig), expected)
    claims = json.loads(_unb64(body))

    async with db_session_factory() as session:
        sessions = (
            await session.scalars(
                select(PartnerSession.id).where(
                    PartnerSession.partner_user_id == uuid.UUID(partner["user_id"])
                )
            )
        ).all()
        audit = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.entity_type == "partner_user",
                    AuditLog.entity_id == partner["user_id"],
                    AuditLog.action == "calculator_link",
                )
            )
        ).all()
    assert claims["aud"] == "teg-calculators-partner"
    assert claims["sub"] == partner["user_id"]
    assert [str(s) for s in sessions] == [claims["sid"]]
    assert claims["exp"] - claims["iat"] == 60
    assert isinstance(claims["jti"], str) and len(claims["jti"]) >= 16
    assert len(audit) == 1

    # A second press gives a fresh token.
    again = (await client.post("/api/v1/partner/calculator-link", json={})).json()["url"]
    assert again != url


@pytest.mark.parametrize(
    ("status", "engagements"),
    [
        ("draft", ("active",)),
        ("suspended", ("active",)),
        ("terminated", ("active",)),
        ("active", ()),
        ("active", ("approved", "terminated")),
    ],
)
async def test_inactive_partner_or_no_active_engagement_is_refused(
    client, make_partner, link_settings, status, engagements
):
    partner = await make_partner(status=status, engagement_statuses=engagements)
    await sign_in(client, partner)
    r = await client.post("/api/v1/partner/calculator-link", json={})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "forbidden"


async def test_no_partner_cookie_is_401(client, link_settings):
    client.cookies.clear()
    r = await client.post("/api/v1/partner/calculator-link", json={})
    assert r.status_code == 401


async def test_without_the_secret_the_link_is_not_configured(client, make_partner):
    from app.core.config import get_settings

    config = get_settings()
    saved = config.partner_link_secret
    config.partner_link_secret = None
    try:
        partner = await make_partner()
        await sign_in(client, partner)
        r = await client.post("/api/v1/partner/calculator-link", json={})
        assert r.status_code == 503 and r.json()["code"] == "not_configured"
    finally:
        config.partner_link_secret = saved
