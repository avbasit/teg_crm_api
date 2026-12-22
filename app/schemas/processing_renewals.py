"""Processing P8 part 2a: renewals (valid-until dates, renewal files) and the company link."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


class ValidUntilItem(BaseModel):
    """One applicant's "Valid until" date (None clears it)."""

    applicant_id: uuid.UUID
    valid_until: date | None = None


class ValidUntilSave(BaseModel):
    """`PUT /processing/files/{id}/valid-until`."""

    items: list[ValidUntilItem] = Field(min_length=1, max_length=30)


class FileLink(BaseModel):
    """Another processing file (renewed by, or renewing, this one)."""

    id: uuid.UUID
    file_number: str
    status: str
    opened_at: datetime


class RenewalInfo(BaseModel):
    """File 360: what this file renews, what renews it, and the next expiry."""

    renewal_of: FileLink | None = None
    renewals: list[FileLink] = Field(default_factory=list)
    next_valid_until: date | None = None
    """The earliest "Valid until" of the applicants included."""


class RenewalApplicant(BaseModel):
    """An applicant whose visa, card or passport expires."""

    id: uuid.UUID
    full_name: str
    relationship: str
    valid_until: date


class RenewalRow(BaseModel):
    """One file on Processing › Renewals."""

    file_id: uuid.UUID
    file_number: str
    client_name: str
    programme: str
    status: str
    case_manager: str | None
    sales_owner: str | None
    valid_until: date
    """The earliest date of the applicants listed."""
    days_left: int
    applicants: list[RenewalApplicant]
    renewal_file: FileLink | None
    """The renewal file opened from it, if any."""


class RenewalCounts(BaseModel):
    """How many files fall due in each window (from today)."""

    expired: int = 0
    within_30: int = 0
    within_60: int = 0
    within_90: int = 0


class ProgrammeOption(BaseModel):
    """A programme to filter by."""

    id: uuid.UUID
    name: str


class RenewalList(BaseModel):
    """`GET /processing/renewals`."""

    rows: list[RenewalRow]
    counts: RenewalCounts
    programmes: list[ProgrammeOption]


class CompanyEvent(BaseModel):
    """An open compliance cycle of a company (licence renewal, CT or VAT filing)."""

    kind: str
    due_date: date


class CompanyRef(BaseModel):
    """A company from Business Formation, as shown on File 360."""

    id: uuid.UUID
    lead_id: uuid.UUID
    company_name: str
    client_name: str
    jurisdiction_name: str
    country: str
    renewal_date: date
    ct_filing_date: date | None
    vat_first_filing_date: date | None
    status: str
    open_events: list[CompanyEvent] = Field(default_factory=list)


class CompanyLinkIn(BaseModel):
    """`PUT /processing/files/{id}/company` (None unlinks)."""

    business_entity_id: uuid.UUID | None = None


class CompanyOptions(BaseModel):
    """Companies to link: the client's first, then matches for a search."""

    items: list[CompanyRef]


class LinkedVisaFile(BaseModel):
    """A processing file linked to a company (Business Formation side)."""

    id: uuid.UUID
    file_number: str
    programme: str
    status: str
    applicants: list[RenewalApplicant]
    """Included applicants with a "Valid until" date."""
