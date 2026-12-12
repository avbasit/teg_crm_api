"""Staff commission: rates per programme (with per-person rates) and commission earned."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

RateType = Literal["percent", "fixed", "none"]


class StaffRef(BaseModel):
    """A staff member."""

    id: uuid.UUID
    full_name: str
    staff_code: str | None = None


class ProgrammeRef(BaseModel):
    """A programme that can carry a commission rate."""

    id: uuid.UUID
    name: str


class StaffRateOut(BaseModel):
    """A rate in force now: standard (``user_id`` null) or one staff member's own."""

    program_id: uuid.UUID
    user_id: uuid.UUID | None
    rate_type: RateType
    rate_value: Decimal
    currency: str | None
    notes: str | None
    updated_at: datetime


class StaffRateIn(BaseModel):
    """`PUT /staff-commission/rates`: set or clear a rate (``rate_type`` null clears it)."""

    program_id: uuid.UUID
    user_id: uuid.UUID | None = Field(
        default=None, description="A staff member's own rate; leave empty for the standard rate."
    )
    rate_type: RateType | None = Field(
        description="percent (of the deal value), fixed (per closed deal) or none (no "
        "commission). null clears it (standard: no rate; staff member: use the standard rate)."
    )
    rate_value: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Za-z]{3}$")
    notes: str | None = Field(default=None, max_length=300)


class AppliedRate(BaseModel):
    """The rate a deal was worked out with."""

    rate_type: RateType
    rate_value: Decimal
    currency: str | None
    personal: bool = Field(description="The staff member's own rate rather than the standard.")


class Amount(BaseModel):
    """An amount in one currency."""

    currency: str
    amount: Decimal


class CommissionDeal(BaseModel):
    """A Deal Closed lead and the commission it earned its owner."""

    lead_id: uuid.UUID
    lead_name: str
    owner: StaffRef
    programme: str | None
    closed_at: datetime
    deal_value: Decimal | None
    deal_currency: str | None
    rate: AppliedRate | None
    commission: Amount | None
    issue: Literal["no_programme", "no_rate", "no_deal_value"] | None = Field(
        description="Why the commission couldn't be worked out."
    )


class StaffTotal(BaseModel):
    """One staff member's commission in the period."""

    user: StaffRef
    deals: int
    amounts: list[Amount]
    to_check: int = Field(description="Deals whose commission couldn't be worked out.")


class StaffCommissionOut(BaseModel):
    """Rates, staff in view and the commission earned in the period."""

    can_edit: bool
    scope: str
    date_from: date
    date_to: date
    timezone: str
    default_currency: str
    programmes: list[ProgrammeRef]
    staff: list[StaffRef]
    rates: list[StaffRateOut]
    totals: list[StaffTotal]
    deals: list[CommissionDeal]
