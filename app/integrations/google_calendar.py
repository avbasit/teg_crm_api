"""Google Calendar client: lead follow-ups become events (decided 22 Dec 2026).

Only the Super Admin is on Google Workspace, so the CRM works *as that account*: the
service account (the same key as Drive) is allowed "domain-wide delegation" for the
Calendar scope in the Workspace admin console, and signs its token request with
``sub`` = the Workspace address. Events go into a "CRM follow-ups" calendar owned by
that account, with the assignee as a guest, so each staff member sees the follow-up in
their own (Gmail) calendar without connecting anything.

Tests and local runs use :class:`FakeCalendar` (in memory), chosen by :func:`get_calendar`.
"""

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import get_settings
from app.integrations.drive import TOKEN_URL, _b64, _pem, read_key_json

SCOPE = "https://www.googleapis.com/auth/calendar"
API = "https://www.googleapis.com/calendar/v3"
CALENDAR_NAME = "CRM follow-ups"


class CalendarError(Exception):
    """Google Calendar refused or failed a request."""


class CalendarNotConfiguredError(CalendarError):
    """The service account key is missing (Vercel environment variable)."""


class EventGoneError(CalendarError):
    """The event (or calendar) no longer exists in Google."""


class EventExistsError(CalendarError):
    """An event with this ID is already in the calendar (perhaps deleted there)."""


@dataclass
class EventData:
    """What a follow-up event shows."""

    summary: str
    description: str
    start: datetime
    end: datetime
    time_zone: str
    guest: str | None
    private: dict[str, str] = field(default_factory=dict)


class CalendarApi(Protocol):
    """What the CRM needs from Google Calendar (real client and fake both provide it)."""

    @property
    def client_id(self) -> str | None: ...  # noqa: D102
    @property
    def service_account(self) -> str | None: ...  # noqa: D102
    async def create_calendar(self, account: str, name: str, time_zone: str) -> str: ...  # noqa: D102
    async def calendar_exists(self, account: str, calendar_id: str) -> bool: ...  # noqa: D102
    async def insert_event(  # noqa: D102
        self,
        account: str,
        calendar_id: str,
        event: EventData,
        notify: bool,
        event_id: str | None = None,
    ) -> str: ...
    async def update_event(  # noqa: D102
        self, account: str, calendar_id: str, event_id: str, event: EventData, notify: bool
    ) -> None: ...
    async def delete_event(  # noqa: D102
        self, account: str, calendar_id: str, event_id: str, notify: bool
    ) -> None: ...


def _body(event: EventData) -> dict[str, Any]:
    body: dict[str, Any] = {
        "summary": event.summary,
        "description": event.description,
        "start": {"dateTime": event.start.isoformat(), "timeZone": event.time_zone},
        "end": {"dateTime": event.end.isoformat(), "timeZone": event.time_zone},
        "attendees": [{"email": event.guest}] if event.guest else [],
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 10}]},
        "guestsCanModify": False,
        "guestsCanInviteOthers": False,
        "transparency": "transparent",  # a reminder, not busy time
        "status": "confirmed",  # also brings back an event someone deleted in Google
    }
    if event.private:
        body["extendedProperties"] = {"private": event.private}
    return body


def _send(notify: bool) -> dict[str, str]:
    return {"sendUpdates": "all" if notify else "none"}


def api_disabled_message(text: str) -> str:
    """Say which Google Cloud project needs the Calendar API, with Google's own link."""
    project = re.search(r"project[= ](\d+)", text)
    number = project.group(1) if project else None
    link = (
        f"https://console.cloud.google.com/apis/library/calendar-json.googleapis.com?project={number}"
        if number
        else None
    )
    where = f"project {number}" if number else "the service account's Google Cloud project"
    message = (
        f"The Google Calendar API is turned off in {where} (the project the CRM's service "
        "account key belongs to)."
    )
    if link:
        message += f" Open {link} and choose Enable, then wait 2-5 minutes and try again."
    else:
        message += " Turn it on in APIs & Services › Library › Google Calendar API."
    return message


class GoogleCalendar:
    """Calendar v3 over HTTPS, as a Workspace user (domain-wide delegation)."""

    def __init__(self, key_json: str) -> None:
        """Read the service account key (the same JSON as Drive)."""
        key = read_key_json(key_json)
        self._email: str = key["client_email"]
        self._client_id: str | None = key.get("client_id")
        try:
            private_key = serialization.load_pem_private_key(
                _pem(key["private_key"]).encode(), password=None
            )
        except Exception as exc:  # noqa: BLE001 - any unreadable key is a setup problem
            raise CalendarNotConfiguredError(
                "GOOGLE_SERVICE_ACCOUNT_JSON: the private_key can't be read."
            ) from exc
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise CalendarNotConfiguredError("The service account key is not an RSA key.")
        self._key = private_key
        self._tokens: dict[str, tuple[str, float]] = {}

    @property
    def client_id(self) -> str | None:
        """The service account's client ID (pasted into domain-wide delegation)."""
        return self._client_id

    @property
    def service_account(self) -> str | None:
        """The service account's email; its domain names the Google Cloud project."""
        return self._email

    async def _access_token(self, account: str) -> str:
        cached = self._tokens.get(account.lower())
        if cached and time.time() < cached[1] - 60:
            return cached[0]
        now = int(time.time())
        header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64(
            json.dumps(
                {
                    "iss": self._email,
                    "sub": account,
                    "scope": SCOPE,
                    "aud": TOKEN_URL,
                    "iat": now,
                    "exp": now + 3600,
                }
            ).encode()
        )
        signature = self._key.sign(
            f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                response = await http.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": f"{header}.{claims}.{_b64(signature)}",
                    },
                )
        except httpx.HTTPError as exc:
            raise CalendarError(f"Couldn't reach Google sign-in: {exc}") from exc
        if response.status_code != 200:
            error = ""
            try:
                error = response.json().get("error", "")
            except ValueError:
                pass
            if error in ("unauthorized_client", "access_denied"):
                raise CalendarError(
                    "Google refused: domain-wide delegation for the Calendar scope isn't set "
                    "up for this service account in the Workspace admin console (it can take "
                    "a few minutes to apply after saving)."
                )
            if error == "invalid_grant":
                raise CalendarError(
                    f"Google refused the account {account}: it must be a Google Workspace "
                    "user in your domain."
                )
            raise CalendarError(
                f"Google sign-in failed ({response.status_code}): {response.text[:200]}"
            )
        body = response.json()
        token = body["access_token"]
        self._tokens[account.lower()] = (token, time.time() + int(body.get("expires_in", 3600)))
        return token

    async def _request(self, account: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self._access_token(account)}"}
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                response = await http.request(method, f"{API}{path}", headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise CalendarError(f"Couldn't reach Google Calendar: {exc}") from exc
        if response.status_code in (404, 410):
            raise EventGoneError("Not found in Google Calendar.")
        if response.status_code == 409:
            raise EventExistsError("The event is already in Google Calendar.")
        if response.status_code == 403 and (
            "accessNotConfigured" in response.text or "SERVICE_DISABLED" in response.text
        ):
            raise CalendarError(api_disabled_message(response.text))
        if response.status_code >= 400:
            raise CalendarError(
                f"Calendar {method} failed ({response.status_code}): {response.text[:200]}"
            )
        return response

    async def create_calendar(self, account: str, name: str, time_zone: str) -> str:
        """Create a calendar in the account and return its ID."""
        response = await self._request(
            account, "POST", "/calendars", json={"summary": name, "timeZone": time_zone}
        )
        return response.json()["id"]

    async def calendar_exists(self, account: str, calendar_id: str) -> bool:
        """Whether the account can still open this calendar."""
        try:
            await self._request(account, "GET", f"/calendars/{quote(calendar_id, safe='')}")
        except EventGoneError:
            return False
        return True

    async def insert_event(
        self,
        account: str,
        calendar_id: str,
        event: EventData,
        notify: bool,
        event_id: str | None = None,
    ) -> str:
        """Add an event; returns its ID. A given ``event_id`` makes retries safe."""
        body = _body(event)
        if event_id:
            body["id"] = event_id
        response = await self._request(
            account,
            "POST",
            f"/calendars/{quote(calendar_id, safe='')}/events",
            params=_send(notify),
            json=body,
        )
        return response.json()["id"]

    async def update_event(
        self, account: str, calendar_id: str, event_id: str, event: EventData, notify: bool
    ) -> None:
        """Replace an event's time, title and guest (EventGoneError if it was deleted)."""
        await self._request(
            account,
            "PUT",
            f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            params=_send(notify),
            json=_body(event),
        )

    async def delete_event(
        self, account: str, calendar_id: str, event_id: str, notify: bool
    ) -> None:
        """Remove an event (already gone counts as done)."""
        try:
            await self._request(
                account,
                "DELETE",
                f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                params=_send(notify),
            )
        except EventGoneError:
            return


class FakeCalendar:
    """In-memory calendar for tests and local runs."""

    def __init__(self) -> None:
        """Start empty."""
        self.calendars: dict[str, tuple[str, str]] = {}  # id -> (account, name)
        self.events: dict[str, tuple[str, EventData]] = {}  # id -> (calendar id, event)
        self.deleted: dict[str, str] = {}  # id -> calendar id (Google keeps deleted IDs)
        self.fail: str | None = None  # set to make every call fail with this message

    @property
    def client_id(self) -> str | None:
        """A made-up client ID."""
        return "000000000000000000000"

    @property
    def service_account(self) -> str | None:
        """A made-up service account."""
        return "crm-drive@example-project.iam.gserviceaccount.com"

    def _check(self) -> None:
        if self.fail:
            raise CalendarError(self.fail)

    async def create_calendar(self, account: str, name: str, time_zone: str) -> str:  # noqa: ARG002
        """Create a calendar."""
        self._check()
        calendar_id = f"fake-{uuid.uuid4().hex[:12]}@group.calendar.google.com"
        self.calendars[calendar_id] = (account, name)
        return calendar_id

    async def calendar_exists(self, account: str, calendar_id: str) -> bool:  # noqa: ARG002
        """Whether the calendar is there."""
        self._check()
        return calendar_id in self.calendars

    async def insert_event(
        self,
        account: str,  # noqa: ARG002
        calendar_id: str,
        event: EventData,
        notify: bool,  # noqa: ARG002
        event_id: str | None = None,
    ) -> str:
        """Add an event."""
        self._check()
        if calendar_id not in self.calendars:
            raise EventGoneError("Not found in Google Calendar.")
        event_id = event_id or uuid.uuid4().hex
        held = self.events.get(event_id, (self.deleted.get(event_id), None))[0]
        if held == calendar_id:  # IDs are unique within a calendar, as in Google
            raise EventExistsError("The event is already in Google Calendar.")
        self.deleted.pop(event_id, None)
        self.events[event_id] = (calendar_id, event)
        return event_id

    async def update_event(
        self,
        account: str,
        calendar_id: str,
        event_id: str,
        event: EventData,
        notify: bool,  # noqa: ARG002
    ) -> None:
        """Replace an event (brings back a deleted one, as Google does)."""
        self._check()
        held = self.events.get(event_id, (self.deleted.get(event_id), None))[0]
        if held != calendar_id:
            raise EventGoneError("Not found in Google Calendar.")
        self.deleted.pop(event_id, None)
        self.events[event_id] = (calendar_id, event)

    async def delete_event(
        self,
        account: str,
        calendar_id: str,
        event_id: str,
        notify: bool,  # noqa: ARG002
    ) -> None:
        """Remove an event."""
        self._check()
        held = self.events.pop(event_id, None)
        if held:
            self.deleted[event_id] = held[0]


_client: CalendarApi | None = None


def get_calendar() -> CalendarApi:
    """The Calendar client: Google when the key is set, the in-memory fake on a local machine.

    Raises:
        CalendarNotConfiguredError: outside local development without the key.
    """
    global _client  # noqa: PLW0603 - process-wide singleton, swapped only in tests
    if _client is None:
        settings = get_settings()
        if settings.google_service_account_json:
            _client = GoogleCalendar(settings.google_service_account_json)
        elif settings.app_env == "local":
            _client = FakeCalendar()
        else:
            raise CalendarNotConfiguredError(
                "Google isn't set up: add GOOGLE_SERVICE_ACCOUNT_JSON in Vercel, then redeploy."
            )
    return _client


def use_calendar(client: CalendarApi | None) -> None:
    """Swap the client (tests)."""
    global _client  # noqa: PLW0603
    _client = client
