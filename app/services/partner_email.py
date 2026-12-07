"""Emails to partners (from partners@tegconsultancy.com), each logged in ``email_logs``.

A failed send never fails the request that caused it: the log row records the error.
"""

import logging
import uuid
from datetime import UTC, datetime
from html import escape

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.integrations.email import EmailError, Message, email_configured, get_email
from app.models.partners import EmailLog

log = logging.getLogger(__name__)


def web_link(path: str) -> str:
    """An absolute link into the web app (``/partner/...``)."""
    return f"{get_settings().public_web_url.rstrip('/')}{path}"


BUTTON = (
    "background:#111827;color:#fff;padding:10px 18px;border-radius:6px;"
    "text-decoration:none;display:inline-block"
)
NOTE = "margin:0 0 14px;color:#6b7280;font-size:13px"


def _html(paragraphs: list[str], link: tuple[str, str] | None) -> str:
    body = "".join(f'<p style="margin:0 0 14px">{escape(p)}</p>' for p in paragraphs)
    if link:
        label, url = link
        body += (
            f'<p style="margin:22px 0"><a href="{escape(url)}" style="{BUTTON}">'
            f"{escape(label)}</a></p>"
            f'<p style="{NOTE}">Or copy this link: {escape(url)}</p>'
        )
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5;'
        "color:#1f2937;"
        f'max-width:560px">{body}<p style="margin:28px 0 0;color:#6b7280;font-size:13px">'
        "TEG Consultancy · Partner Portal</p></div>"
    )


async def send(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    to: str,
    template: str,
    subject: str,
    paragraphs: list[str],
    link: tuple[str, str] | None = None,
) -> bool:
    """Send one email and log it. Returns whether it was handed to the provider.

    The log row is added to the session; the caller's commit saves it.
    """
    entry = EmailLog(
        organization_id=organization_id, to_email=to, template=template, status="queued"
    )
    session.add(entry)
    text = "\n\n".join(paragraphs + ([f"{link[0]}: {link[1]}"] if link else []))
    if not email_configured() and get_settings().app_env != "local":
        entry.status, entry.error = "failed", "RESEND_API_KEY is not set"
        log.warning("Partner email %s not sent: email is not configured", template)
        return False
    try:
        entry.provider_message_id = await get_email().send(
            Message(to=to, subject=subject, html=_html(paragraphs, link), text=text)
        )
    except (EmailError, OSError) as exc:  # network errors included
        entry.status, entry.error = "failed", str(exc)[:500]
        log.warning("Partner email %s failed: %s", template, exc)
        return False
    entry.status, entry.sent_at = "sent", datetime.now(UTC)
    return True
