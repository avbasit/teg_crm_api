"""Processing P6: KYC/AML records, the compliance gate, compliance pack and client consent."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.processing import ConsentMethod, ConsentOut, FileStatus, Relationship
from app.schemas.users import UserRef

CheckResult = Literal["clear", "match", "skipped"]
Risk = Literal["low", "medium", "high"]
RecordStatus = Literal["open", "review", "director", "approved", "returned"]
KycState = Literal["missing", "open", "review", "director", "approved", "returned"]
"""``missing``: no record yet."""


def _clean(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


class KycIn(BaseModel):
    """What the checker fills in (all optional until it is sent for approval)."""

    pep: CheckResult | None = None
    pep_notes: str | None = Field(default=None, max_length=2000)
    sanctions: CheckResult | None = None
    sanctions_notes: str | None = Field(default=None, max_length=2000)
    adverse_media: CheckResult | None = None
    adverse_media_notes: str | None = Field(default=None, max_length=2000)
    screened_with: str | None = Field(default=None, max_length=200)
    source_of_funds: str | None = Field(default=None, max_length=4000)
    source_of_wealth: str | None = Field(default=None, max_length=4000)
    risk_rating: Risk | None = None
    risk_notes: str | None = Field(default=None, max_length=2000)
    checked_by_user_id: uuid.UUID | None = None
    checked_on: date | None = None

    @field_validator(
        "pep_notes",
        "sanctions_notes",
        "adverse_media_notes",
        "screened_with",
        "source_of_funds",
        "source_of_wealth",
        "risk_notes",
    )
    @classmethod
    def _text(cls, value: str | None) -> str | None:
        return _clean(value)


class KycEvidenceOut(BaseModel):
    """An uploaded screenshot or report."""

    id: uuid.UUID
    file_name: str
    mime_type: str
    size_bytes: int
    uploaded_by: UserRef | None
    uploaded_at: datetime


class KycRecordOut(BaseModel):
    """An applicant's KYC record."""

    id: uuid.UUID
    pep: CheckResult | None
    pep_notes: str | None
    sanctions: CheckResult | None
    sanctions_notes: str | None
    adverse_media: CheckResult | None
    adverse_media_notes: str | None
    screened_with: str | None
    source_of_funds: str | None
    source_of_wealth: str | None
    risk_rating: Risk | None
    risk_notes: str | None
    checked_by: UserRef | None
    checked_on: date | None
    status: RecordStatus
    submitted_by: UserRef | None
    submitted_at: datetime | None
    approved_by: UserRef | None
    approved_at: datetime | None
    director_by: UserRef | None
    director_at: datetime | None
    returned_reason: str | None
    returned_by: UserRef | None
    returned_at: datetime | None
    evidence: list[KycEvidenceOut]
    missing: list[str]
    """What must be filled in before it can go for approval."""
    skipped: list[str]
    """Checks marked skipped (shown to the approver)."""
    updated_at: datetime


class KycApplicant(BaseModel):
    """One applicant on the KYC tab."""

    applicant_id: uuid.UUID
    full_name: str
    relationship: Relationship
    date_of_birth: date | None
    is_included: bool
    adult: bool
    """18 or over today (or no date of birth on file)."""
    required: bool
    """Included and adult: an approved record is needed before Submitted."""
    state: KycState
    record: KycRecordOut | None


class KycAllowed(BaseModel):
    """What the signed-in user may do on the KYC tab."""

    edit: bool
    approve: bool
    """Approve or return records (the Compliance Officer)."""
    director: bool
    """Approve high-risk records (Super Admin)."""
    export: bool
    """Download the compliance pack."""
    hold: bool
    """Put the file on compliance hold or release it."""


class FileKyc(BaseModel):
    """The KYC tab of a file."""

    file_id: uuid.UUID
    file_status: FileStatus
    applicants: list[KycApplicant]
    blockers: list[str]
    consent: ConsentOut | None
    consent_form_version: int | None
    staff: list[UserRef]
    """Who can be named as the checker."""
    allowed: KycAllowed


class ReasonIn(BaseModel):
    """A reason (returning a record, withdrawing consent)."""

    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("Give a reason.")
        return text


class KycUploadTicket(BaseModel):
    """Where the browser sends the evidence file."""

    evidence_id: uuid.UUID
    upload_url: str


class KycUploadComplete(BaseModel):
    """The upload finished: Drive's id for the file."""

    evidence_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)


class KycQueueItem(BaseModel):
    """An applicant on the Compliance page."""

    file_id: uuid.UUID
    file_number: str
    client_name: str
    program_name: str
    file_status: FileStatus
    case_manager: UserRef | None
    applicant_id: uuid.UUID
    applicant_name: str
    relationship: Relationship
    state: KycState
    risk_rating: Risk | None
    checked_by: UserRef | None
    submitted_at: datetime | None
    updated_at: datetime | None


class KycHold(BaseModel):
    """A file on compliance hold."""

    file_id: uuid.UUID
    file_number: str
    client_name: str
    program_name: str
    since: datetime | None
    reason: str | None


class KycQueue(BaseModel):
    """The Compliance page: applicants whose KYC isn't approved yet, and files on hold."""

    items: list[KycQueueItem]
    holds: list[KycHold]


class PackItem(BaseModel):
    """One file in the compliance pack (fetched through the API in parts)."""

    path: str
    """Where it goes in the zip."""
    url: str
    """API path of the file (``?part=n`` gives each part)."""
    mime_type: str
    size_bytes: int


class CompliancePack(BaseModel):
    """What goes into a file's compliance pack."""

    zip_name: str
    index_url: str
    """API path of the index PDF."""
    items: list[PackItem]


# --- Consent ----------------------------------------------------------------------------------


class ConsentIn(BaseModel):
    """Record the client's consent."""

    on: date
    version: int = Field(gt=0)
    method: ConsentMethod
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        return _clean(value)


class ConsentFormOut(BaseModel):
    """A version of the consent form."""

    id: uuid.UUID
    version: int
    title: str
    body: str
    published_at: datetime | None
    published_by: UserRef | None
    updated_at: datetime


class ConsentFormIn(BaseModel):
    """The text of the draft consent form."""

    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)

    @field_validator("title", "body")
    @classmethod
    def _text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("This can't be empty.")
        return text


class ConsentForms(BaseModel):
    """All versions of the consent form, newest first."""

    forms: list[ConsentFormOut]
    can_edit: bool
