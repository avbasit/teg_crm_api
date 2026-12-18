"""The notification bell."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class NotificationOut(BaseModel):
    """One line in the bell."""

    key: str = Field(description="Stable id, e.g. a:123 (assignment), t:<task>, u:<lead>.")
    kind: Literal["assigned", "duplicate", "task", "unassigned", "compliance", "b2b", "processing"]
    title: str
    body: str
    at: datetime
    lead_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    link: str | None = Field(default=None, description="Page to open when there is no lead.")
    unread: bool


class NotificationFeed(BaseModel):
    """`GET /notifications`: the last 7 days, newest first."""

    unread: int
    items: list[NotificationOut]


class MarkRead(BaseModel):
    """`POST /notifications/read`: the items opened, or none to mark everything read."""

    keys: list[str] = Field(default_factory=list, max_length=100)
