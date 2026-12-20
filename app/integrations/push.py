"""Web push: alerts on phones and desktops that allowed them (decision D13, P4).

The browser subscribes with the CRM's public VAPID key and gives us an endpoint on its push
service (Google, Apple, Mozilla, Microsoft); we send an encrypted message there, signed
with the private key. ``pywebpush`` does the encryption; it is synchronous, so sends run in
a worker thread. Tests and local runs use :class:`FakePush`.
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Protocol

from app.core.config import get_settings

log = logging.getLogger(__name__)


class PushGone(Exception):
    """The push service says the subscription no longer exists (remove it)."""


@dataclass
class Target:
    """One subscribed browser."""

    endpoint: str
    p256dh: str
    auth: str


class PushApi(Protocol):
    """What the CRM needs from web push."""

    async def send(self, target: Target, payload: dict[str, str]) -> None: ...  # noqa: D102


class WebPush:
    """Real web push with the VAPID key pair from the Vercel settings."""

    def __init__(self, private_key: str, subject: str) -> None:
        """Keep the private key and contact."""
        self._key = private_key
        self._subject = subject

    async def send(self, target: Target, payload: dict[str, str]) -> None:
        """Send one message (raises PushGone when the subscription has expired)."""
        from pywebpush import WebPushException, webpush  # noqa: PLC0415 - loaded on first send

        def _send() -> None:
            try:
                webpush(
                    {
                        "endpoint": target.endpoint,
                        "keys": {"p256dh": target.p256dh, "auth": target.auth},
                    },
                    data=json.dumps(payload),
                    vapid_private_key=self._key,
                    vapid_claims={"sub": self._subject},
                    ttl=24 * 3600,
                    timeout=10,
                )
            except WebPushException as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in (404, 410):
                    raise PushGone(str(status)) from exc
                raise

        await asyncio.to_thread(_send)


@dataclass
class FakePush:
    """Records messages (tests); ``gone`` endpoints answer as expired."""

    sent: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    gone: set[str] = field(default_factory=set)

    async def send(self, target: Target, payload: dict[str, str]) -> None:
        """Record the message."""
        if target.endpoint in self.gone:
            raise PushGone("410")
        self.sent.append((target.endpoint, payload))


_client: PushApi | None = None


def push_configured() -> bool:
    """Whether the VAPID keys are set (phones can subscribe)."""
    settings = get_settings()
    return bool(settings.vapid_public_key and settings.vapid_private_key)


def push_available() -> bool:
    """Whether alerts can go to browsers and phones (keys set, or the fake in tests)."""
    return _client is not None or push_configured()


def get_push() -> PushApi | None:
    """Web push when configured (or the fake in tests); None when not set up."""
    global _client  # noqa: PLW0603 - process-wide singleton, swapped only in tests
    if _client is None and push_configured():
        settings = get_settings()
        _client = WebPush(settings.vapid_private_key or "", settings.vapid_subject)
    return _client


def use_push(client: PushApi | None) -> None:
    """Swap the client (tests)."""
    global _client  # noqa: PLW0603
    _client = client
