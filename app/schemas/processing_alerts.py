"""Processing P4: alert rules, my alerts, At Risk, and alert delivery settings."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.processing import FileListItem

PushKind = Literal["leads", "tasks", "processing", "updates"]

AlertLevel = Literal["info", "amber", "red"]


class AlertRules(BaseModel):
    """Alert thresholds (Settings › Alert Rules). Empty = that alert is off."""

    sla_amber_pct: int | None = Field(
        default=80, description="Case manager, amber (% of stage time)."
    )
    sla_red_pct: int | None = Field(default=100, description="Case manager, red.")
    sla_hop_pct: int | None = Field(default=120, description="Escalate to Head of Processing.")
    sla_director_pct: int | None = Field(default=150, description="Escalate to Super Admin.")
    docs_missing_cm_days: int | None = 7
    docs_missing_sales_days: int | None = 14
    doc_expiring_first_days: int | None = 30
    doc_expiring_second_days: int | None = 7
    doc_expired_hop: int | None = Field(
        default=1, description="1 = tell Heads of Processing when a document expired unsubmitted."
    )
    rfe_first_days: int | None = 7
    rfe_second_days: int | None = 2
    rfe_hop_days: int | None = 2
    idle_cm_days: int | None = 10
    idle_hop_days: int | None = 20
    snooze_max_days: int | None = 3
    payment_due_alert: int | None = Field(
        default=1, description="1 = tell Finance and the sales owner when a payment falls due."
    )
    payment_hop_days: int | None = Field(
        default=14, description="Tell Heads of Processing this many days after a missed payment."
    )


class MyAlert(BaseModel):
    """An open processing alert for the signed-in user."""

    id: uuid.UUID
    level: AlertLevel
    phase: str
    title: str
    body: str
    link: str | None
    file_id: uuid.UUID | None
    escalated: bool
    raised_at: datetime
    snoozed_until: datetime | None
    snooze_reason: str | None


class MyAlerts(BaseModel):
    """My open alerts and the longest snooze allowed."""

    alerts: list[MyAlert]
    snooze_max_days: int


class SnoozeIn(BaseModel):
    """Snooze an alert until a time, with a reason."""

    until: datetime
    reason: str = Field(min_length=1, max_length=500)


class RiskReason(BaseModel):
    """Why a file is at risk."""

    level: AlertLevel
    text: str


class AtRiskItem(BaseModel):
    """A file at risk."""

    file: FileListItem
    level: AlertLevel
    reasons: list[RiskReason]


class AlertSettings(BaseModel):
    """How the signed-in user gets alerts besides the bell."""

    email: bool
    email_available: bool
    """Alert emails are set up on the server."""
    push_available: bool
    """Phone and browser notifications are set up on the server."""
    push_public_key: str | None
    push_devices: int
    push_muted: list[PushKind]
    """Kinds of phone notification switched off: leads, tasks, processing, updates."""


class AlertSettingsIn(BaseModel):
    """Turn alert emails on or off, and choose which phone notifications to get."""

    email: bool | None = None
    push_muted: list[PushKind] | None = None


class PushSubscriptionIn(BaseModel):
    """A browser's push subscription (from PushManager.subscribe)."""

    endpoint: str = Field(min_length=10, max_length=1000)
    p256dh: str = Field(min_length=10, max_length=200)
    auth: str = Field(min_length=4, max_length=100)


class PushSubscriptionRemove(BaseModel):
    """Stop notifications on one browser."""

    endpoint: str = Field(min_length=10, max_length=1000)
