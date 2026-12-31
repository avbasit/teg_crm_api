"""Partner Portal → partner calculators: the short-lived "Open calculators" link.

The format is fixed by the calculators app (``teg_calculators/docs/partner-calculator-link.md``):
``base64url(JSON) + "." + base64url(HMAC-SHA256(PARTNER_LINK_SECRET, base64url(JSON)))``,
both parts unpadded, the HMAC taken over the base64url text of the first part. The link goes
in the URL fragment, so it never reaches a server log or a Referer header.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Request
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, forbidden
from app.models.partners import PartnerEngagement
from app.repositories.audit_repository import add_audit_log
from app.services.partner_auth_service import PartnerContext

AUDIENCE = "teg-calculators-partner"
LIFETIME_SECONDS = 60
NOT_CONFIGURED = AppError(503, "not_configured", "The calculators link isn't set up yet.")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_link(
    partner_user_id: str, partner_session_id: str, secret: str, calculators_url: str
) -> str:
    """The calculators URL with a 60-second signed token in its fragment."""
    now = int(time.time())
    claims = {
        "aud": AUDIENCE,
        "sub": partner_user_id,
        "sid": partner_session_id,
        "iat": now,
        "exp": now + LIFETIME_SECONDS,
        "jti": secrets.token_urlsafe(16),
    }
    body = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    sig = _b64url(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{calculators_url.rstrip('/')}/partner/enter#t={body}.{sig}"


async def calculator_link(session: AsyncSession, request: Request, partner: PartnerContext) -> str:
    """Sign a link for an active partner with an active engagement, and audit it.

    Raises:
        AppError: 403 when the partner or every engagement isn't active; 503 without a secret.
    """
    settings = get_settings()
    if not settings.partner_link_secret:
        raise NOT_CONFIGURED
    has_active_engagement = await session.scalar(
        select(
            exists().where(
                PartnerEngagement.partner_id == partner.partner_id,
                PartnerEngagement.status == "active",
            )
        )
    )
    if partner.partner.status != "active" or not has_active_engagement:
        raise forbidden("The calculators open once your partnership and an agreement are active.")
    url = sign_link(
        str(partner.user.id),
        str(partner.session.id),
        settings.partner_link_secret,
        settings.calculators_url,
    )
    add_audit_log(
        session,
        organization_id=partner.user.organization_id,
        actor_user_id=None,
        entity_type="partner_user",
        entity_id=partner.user.id,
        action="calculator_link",
        request=request,
    )
    await session.commit()
    return url
