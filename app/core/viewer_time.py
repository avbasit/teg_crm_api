"""The timezone of the person using TEG CRM (decision 6 Dec 2026: the computer's own time).

The web app sends the browser's IANA timezone in ``X-Timezone`` on every request.
"Today", "due today", "overdue" and report days and hours use it. Requests without
one (scheduled jobs, webhooks, API clients) use the organisation's timezone.
"""

from contextvars import ContextVar
from functools import lru_cache
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HEADER = "x-timezone"
FALLBACK = "Asia/Dubai"
_viewer: ContextVar[str | None] = ContextVar("viewer_timezone", default=None)


class HasTimezone(Protocol):
    """Anything with a ``timezone`` (the organisation)."""

    timezone: str | None


@lru_cache(maxsize=512)
def valid_timezone(name: str | None) -> str | None:
    """``name`` if it is a real IANA timezone (e.g. Asia/Karachi), else ``None``."""
    if not name or len(name) > 64 or "/" not in name and name != "UTC":
        return None
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return name


def set_viewer_timezone(name: str | None) -> None:
    """Remember the browser's timezone for this request (ignored if not valid)."""
    _viewer.set(valid_timezone(name))


def timezone_for(org: HasTimezone | None) -> str:
    """The browser's timezone if it sent one, else the organisation's (else Gulf time)."""
    return _viewer.get() or (org.timezone if org and org.timezone else None) or FALLBACK
