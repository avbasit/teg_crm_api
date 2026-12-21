"""Processing P7: what a partner sees of their clients' files, and status updates."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class PartnerFileDocument(BaseModel):
    """A checklist document as the partner sees it (no staff names, no internal notes)."""

    id: uuid.UUID
    name: str
    applicant: str | None
    status: Literal["needed", "send_again", "with_teg", "accepted", "submitted"]
    reason: str | None
    is_required: bool
    needs: list[str]
    can_upload: bool
    uploaded_at: datetime | None


class PartnerFileNote(BaseModel):
    """A note TEG marked for the partner (or the client)."""

    id: uuid.UUID
    body: str
    at: datetime


class PartnerFile(BaseModel):
    """One of the client's files in the Partner Portal."""

    id: uuid.UUID
    file_number: str
    programme: str
    stage: str | None
    stage_since: datetime
    stage_number: int | None
    stage_count: int
    status: Literal[
        "in_progress",
        "on_hold",
        "submitted",
        "decision_received",
        "completed",
        "withdrawn",
        "refused",
        "closed",
    ]
    opened_at: datetime
    target_submission_date: date | None
    documents: list[PartnerFileDocument]
    missing: int
    notes: list[PartnerFileNote]


Channel = Literal["whatsapp", "email_client", "email_partner"]


class StatusUpdateDraft(BaseModel):
    """`GET /processing/files/{id}/status-update`: the message to send, and where it can go."""

    text: str
    client_name: str
    client_email: str | None
    client_phone: str | None
    partner_name: str | None
    partner_email: str | None


class StatusUpdateIn(BaseModel):
    """`POST /processing/files/{id}/status-update`: what was sent and how."""

    text: str = Field(min_length=1, max_length=4000)
    channel: Channel

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Write the message.")
        return value
