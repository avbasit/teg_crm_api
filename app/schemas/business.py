"""Business Formation: company records on a client's lead."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common import ApiModel
from app.schemas.processing_renewals import LinkedVisaFile
from app.schemas.users import UserRef

Jurisdiction = Literal["mainland", "freezone"]
Obligation = Literal["renewal", "ct_filing", "vat_filing"]
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


class BusinessEntityFields(BaseModel):
    """Fields shared by create and update (requirements: Company records > Fields)."""

    client_name: str | None = Field(default=None, max_length=200)
    company_name: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=40, description="Stored as E.164.")
    email: str | None = Field(default=None, pattern=EMAIL_PATTERN, max_length=254)
    residential_address: str | None = Field(default=None, max_length=500)
    country: str | None = Field(
        default=None, pattern=r"^[A-Z]{2}$", description="ISO 3166 code, e.g. GB, AE."
    )
    city: str | None = Field(default=None, max_length=100)
    jurisdiction_type: Jurisdiction | None = None
    jurisdiction_name: str | None = Field(
        default=None, max_length=200, description="Licensing authority or free zone."
    )
    registration_date: date | None = None
    renewal_date: date | None = Field(
        default=None, description="Defaults to one year after the registration date."
    )
    ct_registered_by_teg: bool | None = None
    vat_registered_by_teg: bool | None = None
    ct_filing_date: date | None = Field(default=None, description="Next CT filing due date.")
    vat_first_filing_date: date | None = Field(default=None, description="First VAT filing due.")
    remarks: str | None = Field(default=None, max_length=5000)

    _clean = field_validator(
        "client_name", "company_name", "phone", "email", "residential_address", "city",
        "jurisdiction_name", "remarks", mode="before",
    )(_blank_to_none)  # fmt: skip


class BusinessEntityCreate(BusinessEntityFields):
    """`POST /leads/{id}/business-entities`. Name, phone and email default to the lead's."""

    company_name: str = Field(min_length=1, max_length=200)
    country: str = Field(pattern=r"^[A-Z]{2}$")
    city: str = Field(min_length=1, max_length=100)
    jurisdiction_type: Jurisdiction
    jurisdiction_name: str = Field(min_length=1, max_length=200)
    registration_date: date
    ct_registered_by_teg: bool
    vat_registered_by_teg: bool


class NewClient(BaseModel):
    """A client who isn't in TEG CRM yet: a lead is created for them (owned by you)."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, pattern=EMAIL_PATTERN, max_length=254)

    _clean = field_validator("last_name", "phone", "email", mode="before")(_blank_to_none)

    @model_validator(mode="after")
    def _reachable(self) -> "NewClient":
        if not self.phone and not self.email:
            raise ValueError("Enter the client's phone number or email address.")
        return self


class CompanyWithClient(BusinessEntityCreate):
    """`POST /business-entities`: a company for an existing lead or a new client.

    The lead's programme becomes Business Formation if it isn't one already.
    """

    lead_id: uuid.UUID | None = None
    new_client: NewClient | None = None

    @model_validator(mode="after")
    def _one_client(self) -> "CompanyWithClient":
        if (self.lead_id is None) == (self.new_client is None):
            raise ValueError("Choose an existing lead or enter a new client (one of the two).")
        return self


class BusinessEntityUpdate(BusinessEntityFields):
    """`PATCH /business-entities/{id}`: send only what changes."""


class LeadRef(BaseModel):
    """The client's lead."""

    id: uuid.UUID
    full_name: str
    owner: UserRef | None


class NextDue(BaseModel):
    """The nearest open obligation."""

    obligation: Obligation
    due_date: date
    days_left: int = Field(description="Negative when overdue.")


class CycleOut(BaseModel):
    """An open renewal / CT / VAT cycle (Mark done moves it to the next one)."""

    id: uuid.UUID
    obligation: Obligation
    due_date: date
    days_left: int = Field(description="Negative when overdue.")


class ClosedCycleOut(BaseModel):
    """A renewal / filing already marked done or skipped (Super Admin can reopen it)."""

    id: uuid.UUID
    obligation: Obligation
    due_date: date
    status: Literal["done", "skipped"]
    outcome: Literal["renewed", "filed"] | None
    skip_reason: str | None
    closed_at: datetime | None


class SkipIn(BaseModel):
    """`POST /compliance-events/{id}/skip`."""

    reason: str = Field(min_length=3, max_length=500)


class BusinessEntityOut(ApiModel):
    """A company record, with the next renewal, CT and VAT dates."""

    id: uuid.UUID
    lead: LeadRef
    client_name: str
    company_name: str
    phone: str | None
    email: str | None
    residential_address: str | None
    country: str
    city: str
    jurisdiction_type: Jurisdiction
    jurisdiction_name: str
    registration_date: date
    renewal_date: date
    ct_registered_by_teg: bool
    vat_registered_by_teg: bool
    ct_filing_date: date | None
    vat_first_filing_date: date | None
    next_vat_date: date | None = Field(description="Next quarterly VAT due date from today.")
    next_due: NextDue | None
    open_cycles: list[CycleOut] = Field(default_factory=list)
    can_act: bool | None = Field(
        default=None,
        description="You may mark done or liquidate (lead owner, manager, Super Admin).",
    )
    can_skip: bool | None = Field(default=None, description="Owner's manager or Super Admin.")
    can_reopen: bool | None = Field(default=None, description="Super Admin.")
    recent_cycles: list[ClosedCycleOut] = Field(default_factory=list)
    visa_files: list[LinkedVisaFile] = Field(
        default_factory=list,
        description="Processing files linked to the company, with visa valid-until dates.",
    )
    status: Literal["active", "liquidated"]
    liquidated_at: datetime | None
    remarks: str | None
    created_at: datetime
    updated_at: datetime


class ReminderOut(BaseModel):
    """A renewal / CT / VAT pop-up for the signed-in user (oldest due first)."""

    id: uuid.UUID
    cycle_id: uuid.UUID
    obligation: Obligation
    phase: str = Field(description="e.g. 2_months, 15_days")
    phase_label: str
    due_date: date
    days_left: int = Field(description="Negative when overdue.")
    company_id: uuid.UUID
    company_name: str
    jurisdiction_name: str
    lead: LeadRef
    done_label: str = Field(description="Renewed (renewal) or Filed (CT, VAT).")
    can_act: bool
    can_skip: bool = False
    escalated: bool = Field(
        default=False, description="Overdue and escalated to you (the owner hasn't marked it done)."
    )
