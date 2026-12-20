"""Outbound email through Resend (partners@tegconsultancy.com), plus a fake for tests.

Every send is written to ``email_logs`` by the caller (see ``partner_email``), so a
failed send is visible and can be retried. Docs: resend.com/docs/api-reference/emails.
"""

import logging
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from app.core.config import get_settings

RESEND_URL = "https://api.resend.com/emails"
log = logging.getLogger(__name__)


class EmailError(Exception):
    """The provider refused or failed the send."""


@dataclass
class Message:
    """One email."""

    to: str
    subject: str
    html: str
    text: str
    sender: str | None = None
    """Who it is from (default: ``PARTNER_EMAIL_FROM``)."""


class EmailApi(Protocol):
    """What the CRM needs from an email provider."""

    async def send(self, message: Message) -> str: ...  # noqa: D102 - returns the provider id


class ResendEmail:
    """Resend's HTTPS API."""

    def __init__(self, api_key: str, sender: str) -> None:
        """Use the API key and the verified sender (``PARTNER_EMAIL_FROM``)."""
        self._key = api_key
        self._from = sender

    async def send(self, message: Message) -> str:
        """Send and return Resend's message id."""
        async with httpx.AsyncClient(timeout=20) as http:
            response = await http.post(
                RESEND_URL,
                headers={"Authorization": f"Bearer {self._key}"},
                json={
                    "from": message.sender or self._from,
                    "to": [message.to],
                    "subject": message.subject,
                    "html": message.html,
                    "text": message.text,
                },
            )
        if response.status_code >= 400:
            raise EmailError(
                f"Resend refused the email ({response.status_code}): {response.text[:300]}"
            )
        return str(response.json().get("id", ""))


@dataclass
class FakeEmail:
    """Keeps sent messages in memory (tests read the links out of them)."""

    sent: list[Message] = field(default_factory=list)

    async def send(self, message: Message) -> str:
        """Record the message (and print it, so local development can follow its links)."""
        self.sent.append(message)
        log.info("Fake email to %s: %s | %s", message.to, message.subject, message.text)
        return f"fake-{len(self.sent)}"


_client: EmailApi | None = None


def get_email() -> EmailApi:
    """Resend when ``RESEND_API_KEY`` is set; otherwise the fake (messages go nowhere)."""
    global _client  # noqa: PLW0603 - process-wide singleton, swapped only in tests
    if _client is None:
        settings = get_settings()
        if settings.resend_api_key:
            _client = ResendEmail(settings.resend_api_key, settings.partner_email_from)
        else:
            _client = FakeEmail()
    return _client


def email_configured() -> bool:
    """Whether real email is set up."""
    return bool(get_settings().resend_api_key)


def use_email(client: EmailApi | None) -> None:
    """Swap the client (tests)."""
    global _client  # noqa: PLW0603
    _client = client
