"""Processing P3: document checklists per programme and the documents on a file."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common import ApiModel
from app.schemas.processing import DocumentProgress, ProgramRef, Relationship
from app.schemas.users import UserRef

AppliesTo = Literal[
    "main", "spouse", "children", "adult_dependants", "dependants", "everyone", "file"
]
"""Who provides a document. ``adult_dependants`` = parents, siblings and children aged 18
or over; ``dependants`` = everyone except the main applicant; ``file`` = once per file."""
ValidityUnit = Literal["days", "months", "years"]
DocumentStatus = Literal[
    "requested",
    "received",
    "under_review",
    "needs_correction",
    "verified",
    "submitted",
    "not_applicable",
]
DocumentWarning = Literal["expired", "expiring_soon", "passport_short", "expires_before_target"]


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return value or None


class _DocumentFields(BaseModel):
    """What a checklist item and a document added to a file have in common."""

    name: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)
    """Guidance shown with the document (and in the missing-documents list)."""
    is_required: bool = True
    validity_count: int | None = Field(default=None, ge=1, le=3650)
    validity_unit: ValidityUnit | None = None
    needs_apostille: bool = False
    needs_translation: bool = False
    needs_certified: bool = False
    is_passport: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        clean = _clean(value)
        if not clean:
            raise ValueError("Give the document a name.")
        return clean

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None

    @model_validator(mode="after")
    def _validity(self) -> "_DocumentFields":
        if (self.validity_count is None) != (self.validity_unit is None):
            if self.validity_count is None:
                self.validity_unit = None
            else:
                raise ValueError("Say whether the validity is in days, months or years.")
        return self


# --- Checklists (Settings › Document Checklists) -------------------------------------------


class RequirementIn(_DocumentFields):
    """One checklist item as the Super Admin edits it."""

    id: uuid.UUID | None = None
    """Keep an existing item's id, so files that copied it stay linked."""
    applies_to: AppliesTo = "main"


class RequirementOut(ApiModel):
    """One checklist item."""

    id: uuid.UUID
    position: int
    name: str
    notes: str | None
    applies_to: AppliesTo
    is_required: bool
    validity_count: int | None
    validity_unit: ValidityUnit | None
    needs_apostille: bool
    needs_translation: bool
    needs_certified: bool
    is_passport: bool


class ChecklistSave(BaseModel):
    """A programme's whole checklist, in order."""

    items: list[RequirementIn] = Field(max_length=150)


class ChecklistOut(BaseModel):
    """A programme's checklist."""

    program: ProgramRef
    items: list[RequirementOut]
    min_passport_validity_months: int | None
    open_files: int
    """Open files on the programme (they pick up new items with Update from checklist)."""


class ChecklistSummary(BaseModel):
    """A programme with the size of its checklist."""

    program: ProgramRef
    is_active: bool
    item_count: int
    required_count: int


# --- Documents on a file -------------------------------------------------------------------


class DocumentVersionOut(BaseModel):
    """One upload of a document."""

    id: uuid.UUID
    version: int
    file_name: str
    mime_type: str
    size_bytes: int
    uploaded_by: UserRef | None
    by_partner: bool = False
    uploaded_at: datetime


class FileDocumentOut(BaseModel):
    """A document on a file."""

    id: uuid.UUID
    applicant_id: uuid.UUID | None
    requirement_id: uuid.UUID | None
    name: str
    notes: str | None
    is_required: bool
    validity_count: int | None
    validity_unit: ValidityUnit | None
    needs_apostille: bool
    needs_translation: bool
    needs_certified: bool
    is_passport: bool
    status: DocumentStatus
    status_reason: str | None
    is_apostilled: bool
    is_translated: bool
    is_certified: bool
    original_seen: bool
    issued_on: date | None
    expires_on: date | None
    warnings: list[DocumentWarning]
    verified_by: UserRef | None
    verified_at: datetime | None
    created_from: Literal["checklist", "manual"]
    versions: list[DocumentVersionOut]
    """Newest first."""


class DocumentApplicant(BaseModel):
    """Whose documents a group holds."""

    id: uuid.UUID
    full_name: str
    relationship: Relationship
    is_included: bool


class DocumentGroup(BaseModel):
    """The documents of one applicant (``applicant`` empty = documents for the whole file)."""

    applicant: DocumentApplicant | None
    progress: DocumentProgress
    documents: list[FileDocumentOut]


class DocumentsAllowed(BaseModel):
    """What the signed-in user may do with the file's documents."""

    edit: bool
    """Upload, change details and status, add and remove documents."""
    verify: bool
    """Mark verified or needing correction."""


class FileDocumentsOut(BaseModel):
    """The documents tab of File 360."""

    file_id: uuid.UUID
    groups: list[DocumentGroup]
    progress: DocumentProgress
    missing_text: str
    """The missing documents as a message, ready to copy into WhatsApp or an email."""
    checklist_items: int
    """Items on the programme's checklist (0 = no checklist set up yet)."""
    min_passport_validity_months: int | None
    target_submission_date: date | None
    max_upload_mb: int
    allowed: DocumentsAllowed


class FileDocumentIn(_DocumentFields):
    """A document added to one file by hand."""

    applicant_id: uuid.UUID | None = None
    """Empty = a document for the whole file."""


class FileDocumentUpdate(BaseModel):
    """Changes to a document on a file (only the fields sent change)."""

    status: DocumentStatus | None = None
    status_reason: str | None = Field(default=None, max_length=1000)
    """Required for "Needs correction" and "Not applicable"."""
    is_apostilled: bool | None = None
    is_translated: bool | None = None
    is_certified: bool | None = None
    original_seen: bool | None = None
    issued_on: date | None = None
    expires_on: date | None = None
    """For a document with a validity period this is worked out from the issue date."""
    name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)
    is_required: bool | None = None

    @field_validator("status_reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None


class DocumentUploadStart(BaseModel):
    """A file about to be uploaded for a document."""

    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="", max_length=120)
    size_bytes: int = Field(gt=0)


class DocumentUploadTicket(BaseModel):
    """Where the browser sends the file."""

    version_id: uuid.UUID
    upload_url: str


class DocumentUploadComplete(BaseModel):
    """The upload finished: Drive's id for the file."""

    version_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)
