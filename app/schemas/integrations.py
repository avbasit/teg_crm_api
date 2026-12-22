"""Settings › Integrations: connection status per ad platform (tokens are never returned)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.users import UserRef

Provider = Literal["meta", "tiktok", "linkedin", "snapchat"]


class PageOut(BaseModel):
    """A Facebook Page the connected user manages."""

    id: uuid.UUID
    external_id: str
    name: str
    is_selected: bool
    subscribed: bool = Field(description="Meta sends this Page's new leads to TEG CRM.")


class AdAccountOut(BaseModel):
    """An ad account."""

    id: uuid.UUID
    external_id: str
    name: str
    currency: str
    timezone: str | None
    is_selected: bool


class IntegrationOut(BaseModel):
    """One platform card on Settings › Integrations."""

    provider: Provider
    label: str
    available: bool = Field(description="TEG CRM has a connector for this platform yet.")
    configured: bool = Field(description="The platform app's keys are set in Vercel.")
    status: Literal["not_connected", "connected", "needs_reconnect", "disconnected"]
    connected_as: str | None = None
    connected_by: UserRef | None = None
    connected_at: datetime | None = None
    token_expires_at: datetime | None = None
    assign_mode: Literal["unassigned", "campaign"] = "unassigned"
    pages: list[PageOut] = []
    ad_accounts: list[AdAccountOut] = []
    last_webhook_at: datetime | None = None
    last_lead_sync_at: datetime | None = None
    last_spend_sync_at: datetime | None = None
    last_error: str | None = None
    leads_last_30_days: int = 0
    webhook_url: str | None = None
    redirect_uri: str | None = None


class ConnectUrl(BaseModel):
    """Where to send the browser to sign in with the platform."""

    url: str


class SelectionIn(BaseModel):
    """`PUT /integrations/meta/selection`."""

    page_ids: list[uuid.UUID] = Field(max_length=50)
    ad_account_ids: list[uuid.UUID] = Field(max_length=50)


class AssignModeIn(BaseModel):
    """`PATCH /integrations/meta/settings`."""

    assign_mode: Literal["unassigned", "campaign"]


class SyncIn(BaseModel):
    """`POST /integrations/meta/sync`."""

    what: Literal["leads", "spend"]


class LinkedTo(BaseModel):
    """The CRM campaign an ad campaign / ad set / ad currently feeds."""

    id: uuid.UUID
    name: str


class AdNode(BaseModel):
    """One item when browsing Meta: an ad campaign, ad set or ad."""

    external_id: str
    name: str
    status: str | None = Field(description="Meta's effective status, e.g. ACTIVE, PAUSED.")
    linked_to: LinkedTo | None = None


AdLevel = Literal["campaign", "adset", "ad"]


class AdLinkIn(BaseModel):
    """One link from a CRM campaign to Meta (most specific level wins when routing)."""

    level: AdLevel
    ad_account_id: uuid.UUID
    campaign_id: str = Field(description="Meta ad campaign id")
    campaign_name: str = Field(max_length=300)
    adset_id: str | None = None
    adset_name: str | None = Field(default=None, max_length=300)
    ad_id: str | None = None
    ad_name: str | None = Field(default=None, max_length=300)


class AdLinkOut(AdLinkIn):
    """A saved link, with how many leads it brought in the last 30 days."""

    ad_account_name: str | None = None
    leads_last_30_days: int = 0


class AdLinksSet(BaseModel):
    """`PUT /campaigns/{id}/meta-links`: the full list of links for the campaign."""

    links: list[AdLinkIn] = Field(max_length=200)


class BackfillIn(BaseModel):
    """`POST …/meta/backfill`: fetch past leads (and ad spend) for the last N days.

    Each call works for a few seconds; send ``cursor`` back until ``done`` is true.
    """

    days: int = Field(ge=1, le=90)
    cursor: str | None = Field(default=None, max_length=2000)


class BackfillOut(BaseModel):
    """What one call of "Fetch past leads" did (add the counts up across calls)."""

    created: int
    skipped: int = Field(description="Already in the CRM, or blocked by duplicate rules.")
    failed: int = Field(description="No phone number or email.")
    other_campaigns: int = Field(description="Leads that belong to other CRM campaigns.")
    spend_rows: int
    stage: Literal["leads", "spend"]
    done: bool
    cursor: str | None


class MovedLeads(BaseModel):
    """`POST /campaigns/{id}/meta-links/move-leads`."""

    moved: int


class SyncResult(BaseModel):
    """What a manual or scheduled sync did."""

    created: int = 0
    skipped: int = 0
    failed: int = 0
    spend_rows: int = 0


class CalendarStatusOut(BaseModel):
    """Google Calendar: lead follow-ups as events (Settings › Integrations)."""

    configured: bool = Field(description="The service account key is set in Vercel.")
    connected: bool
    account: str | None = Field(description="The Workspace account the events belong to.")
    calendar_name: str
    notify: bool = Field(description="Guests also get an invitation email.")
    connected_at: datetime | None
    connected_by: UserRef | None
    client_id: str | None = Field(description="Paste into domain-wide delegation.")
    service_account: str | None = Field(
        description="The service account's email (after @: the Google Cloud project)."
    )
    project_id: str | None = Field(
        description="The Google Cloud project where the Calendar API must be on."
    )
    scope: str
    pending: int = Field(description="Follow-ups waiting to reach the calendar.")
    failing: int = Field(description="Of those, how many failed the last try.")
    on_calendar: int
    last_error: str | None
    users_without_email: list[UserRef] = Field(
        description="Active staff without an email: their follow-ups can't be sent."
    )


class CalendarConnectIn(BaseModel):
    """`PUT /integrations/google-calendar`."""

    account: str = Field(min_length=3, max_length=254)
    notify: bool = False


class CalendarNotifyIn(BaseModel):
    """`PATCH /integrations/google-calendar`."""

    notify: bool


class CalendarTestOut(BaseModel):
    """Where the test event went."""

    message: str
    guest: str | None
    start: datetime
