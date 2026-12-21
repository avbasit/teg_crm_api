"""Processing P5: fee templates, payments on a file, partner commission, rates, sign-off."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.processing import NamedRef, ProgramRef
from app.schemas.users import UserRef

PaymentType = Literal[
    "teg_fee", "government_fee", "due_diligence_fee", "investment", "escrow", "third_party"
]
Currency = Literal["AED", "USD", "GBP", "EUR", "PKR", "CAD"]
ForeignCurrency = Literal["USD", "GBP", "EUR", "PKR", "CAD"]
Method = Literal["bank_transfer", "card", "cash", "cheque", "online", "other"]
PaymentKind = Literal["charge", "refund"]
PaymentStatus = Literal["due", "paid", "waived", "requested", "approved", "rejected"]
Money = Decimal

AMOUNT = Field(gt=0, le=Decimal("1000000000"), decimal_places=2)


# --- Fee templates -------------------------------------------------------------------------------


class FeeTemplateSummary(BaseModel):
    """A programme and the size of its fee template."""

    program: ProgramRef
    is_active: bool
    item_count: int


class FeeItemIn(BaseModel):
    """One payment in a fee template (id kept for items that already exist)."""

    id: uuid.UUID | None = None
    route_id: uuid.UUID | None = None
    type: PaymentType
    label: str = Field(min_length=1, max_length=200)
    amount: Money = Field(ge=0, le=Decimal("1000000000"), decimal_places=2)
    currency: Currency
    due_days: int | None = Field(default=None, ge=0, le=3650)
    before_stage: str | None = Field(default=None, max_length=200)


class FeeItemOut(BaseModel):
    """One payment in a fee template."""

    id: uuid.UUID
    route_id: uuid.UUID | None
    type: PaymentType
    label: str
    amount: Money
    currency: Currency
    due_days: int | None
    before_stage: str | None


class FeeTemplateOut(BaseModel):
    """A programme's fee template, with its routes and stage names to choose from."""

    program: ProgramRef
    items: list[FeeItemOut]
    routes: list[NamedRef]
    stages: list[str]
    """The programme's current stage names (for payment gates)."""


class FeeTemplateSave(BaseModel):
    """The whole template, in order."""

    items: list[FeeItemIn] = Field(max_length=100)


# --- Payments on a file -----------------------------------------------------------------------


class ProofOut(BaseModel):
    """Proof of payment kept in Drive."""

    file_name: str
    mime_type: str
    size_bytes: int


class PaymentOut(BaseModel):
    """A payment or refund on a file."""

    id: uuid.UUID
    kind: PaymentKind
    type: PaymentType
    label: str
    amount: Money
    currency: Currency
    amount_aed: Money | None
    """In AED at the rate on the payment date (or the latest rate while unpaid)."""
    due_on: date | None
    before_stage: str | None
    status: PaymentStatus
    overdue: bool
    paid_on: date | None
    method: Method | None
    reference: str | None
    notes: str | None
    refund_of_id: uuid.UUID | None
    reason: str | None
    decided_by: UserRef | None
    decided_at: datetime | None
    decision_note: str | None
    proof: ProofOut | None
    recorded_by: UserRef | None
    from_template: bool
    created_at: datetime


class PaymentProgress(BaseModel):
    """Payment status without amounts (what Sales sees)."""

    total: int
    paid: int
    due: int
    overdue: int
    next_due_on: date | None
    refunds_pending: int


class MoneyTotals(BaseModel):
    """File totals in AED."""

    contracted: Money
    received: Money
    outstanding: Money
    overdue: Money
    refunded: Money
    government_paid: Money
    """Government, due-diligence and third-party costs paid."""
    commission_due: Money
    """Partner commission earned and not yet paid (less clawbacks not yet recovered)."""
    commission_paid: Money
    """Partner commission paid (less clawbacks recovered)."""
    net_to_teg: Money | None
    """TEG fees received less TEG fee refunds and partner commission (Finance and up only)."""
    missing_rates: list[str]
    """Currencies with no exchange rate yet (left out of the totals)."""


class MoneyAllowed(BaseModel):
    """What the signed-in user may do with money on this file."""

    amounts: bool
    edit: bool
    delete: bool
    approve: bool


class FileMoneyOut(BaseModel):
    """The Payments tab of File 360."""

    file_id: uuid.UUID
    allowed: MoneyAllowed
    progress: PaymentProgress
    totals: MoneyTotals | None
    payments: list[PaymentOut]
    stages: list[str]
    template_items_available: int
    """Fee template payments not yet on this file."""
    signed_off_at: datetime | None
    signed_off_by: UserRef | None
    sign_off_blockers: list[str]
    commission: "FileCommissionOut | None"
    """Partner commission (files with a partner, for those who see amounts)."""


class PaymentIn(BaseModel):
    """Add a payment to the schedule."""

    type: PaymentType
    label: str = Field(min_length=1, max_length=200)
    amount: Money = AMOUNT
    currency: Currency
    due_on: date | None = None
    before_stage: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class PaymentUpdate(BaseModel):
    """Change a payment that isn't settled yet (only the fields sent)."""

    type: PaymentType | None = None
    label: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Money | None = Field(default=None, gt=0, le=Decimal("1000000000"), decimal_places=2)
    currency: Currency | None = None
    due_on: date | None = None
    before_stage: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class RecordPaymentIn(BaseModel):
    """Money received (or a refund paid out)."""

    paid_on: date
    method: Method
    reference: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class ReasonIn(BaseModel):
    """A reason (waive a charge, lift a gate, reverse commission)."""

    reason: str = Field(min_length=1, max_length=1000)


class RefundIn(BaseModel):
    """Ask for a refund (Finance approves it before it's paid)."""

    type: PaymentType
    label: str = Field(min_length=1, max_length=200)
    amount: Money = AMOUNT
    currency: Currency
    reason: str = Field(min_length=1, max_length=1000)
    refund_of_id: uuid.UUID | None = None


class DecideIn(BaseModel):
    """Approve or reject a refund (a note is needed to reject)."""

    approve: bool
    note: str | None = Field(default=None, max_length=1000)


class ProofUploadStart(BaseModel):
    """A proof of payment about to be uploaded."""

    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="", max_length=120)
    size_bytes: int = Field(gt=0)


class ProofUploadTicket(BaseModel):
    """Where the browser sends the file."""

    payment_id: uuid.UUID
    upload_url: str


class ProofUploadComplete(BaseModel):
    """The upload finished: Drive's id for the file."""

    payment_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)


class SignOffIn(BaseModel):
    """Sign the file's money off, or undo that."""

    signed: bool


# --- Payments page -------------------------------------------------------------------------------

QueueView = Literal["overdue", "upcoming", "refunds", "received"]


class QueueFile(BaseModel):
    """The file a payment belongs to."""

    id: uuid.UUID
    file_number: str
    client_name: str
    program: str
    case_manager: str | None


class QueueItem(BaseModel):
    """A payment on the Payments page."""

    payment: PaymentOut
    file: QueueFile


class PaymentQueue(BaseModel):
    """Payments across files for one view, and how many each view has."""

    view: QueueView
    items: list[QueueItem]
    counts: dict[str, int]
    total_aed: Money


# --- Partner commission ---------------------------------------------------------------------

CommissionKind = Literal["earned", "clawback"]
CommissionStatus = Literal["accrued", "approved", "paid", "reversed"]
CommissionView = Literal["accrued", "approved", "paid"]


class CommissionTerms(BaseModel):
    """The partner's Annex 1 commission rate that applies to the file."""

    partner: NamedRef
    engagement_type: str | None
    agreement_reference: str | None
    annex_version: int | None
    rate_type: Literal["percent", "fixed"] | None
    rate_value: Decimal | None
    currency: str | None
    text: str
    """``10% of each TEG fee payment`` or why no commission is earned."""
    earns: bool
    """False when there is no rate to apply (none, to be agreed, or no Annex 1)."""


class CommissionOut(BaseModel):
    """Commission earned on one TEG fee payment (or clawed back on a TEG fee refund)."""

    id: uuid.UUID
    kind: CommissionKind
    payment_id: uuid.UUID
    payment_label: str
    payment_kept: bool
    """False when the client payment it came from is no longer recorded as received."""
    rate_type: Literal["percent", "fixed"]
    rate_value: Decimal
    amount: Money
    """Negative for a clawback."""
    currency: Currency
    amount_aed: Money | None
    due_on: date
    status: CommissionStatus
    overdue: bool
    approved_by: UserRef | None
    approved_at: datetime | None
    paid_on: date | None
    method: Method | None
    reference: str | None
    notes: str | None
    paid_by: UserRef | None
    reversed_reason: str | None
    reversed_by: UserRef | None
    reversed_at: datetime | None
    created_at: datetime


class FileCommissionOut(BaseModel):
    """Partner commission on a file."""

    terms: CommissionTerms
    items: list[CommissionOut]
    due_aed: Money
    paid_aed: Money


class CommissionPaidIn(BaseModel):
    """Commission paid to the partner (or a clawback recovered from them)."""

    paid_on: date
    method: Method
    reference: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class CommissionQueueItem(BaseModel):
    """A commission on the Payments page."""

    commission: CommissionOut
    file: QueueFile
    partner: NamedRef


class CommissionQueue(BaseModel):
    """Partner commission across files for one view, and how many each view has."""

    view: CommissionView
    items: list[CommissionQueueItem]
    counts: dict[str, int]
    total_aed: Money


class PartnerEarning(BaseModel):
    """Commission on one of the partner's clients, as the Partner Portal shows it."""

    id: uuid.UUID
    client_name: str
    program_name: str
    instalment: str
    kind: CommissionKind
    rate_text: str
    amount: Money
    currency: Currency
    status: Literal["accrued", "approved", "paid"]
    earned_on: date | None
    """When TEG received the client payment (or paid the refund)."""
    due_on: date
    paid_on: date | None
    reference: str | None


class EarningTotal(BaseModel):
    """Commission totals in one currency."""

    currency: Currency
    earned: Money
    paid: Money
    owed: Money


class PartnerEarnings(BaseModel):
    """The partner's commission on their clients' files."""

    items: list[PartnerEarning]
    totals: list[EarningTotal]


# --- Exchange rates ---------------------------------------------------------------------------


class FxRateOut(BaseModel):
    """One rate: how many AED one unit of the currency is worth on that day."""

    day: date
    currency: ForeignCurrency
    aed_per_unit: Decimal
    source: Literal["api", "manual"]
    set_by: UserRef | None
    updated_at: datetime


class FxRatesOut(BaseModel):
    """Latest rate per currency and the last 30 days of rates."""

    latest: list[FxRateOut]
    recent: list[FxRateOut]
    last_fetch_at: datetime | None
    last_fetch_ok: bool | None


class FxRateIn(BaseModel):
    """Set a rate by hand (wins over the daily fetch for that day)."""

    day: date
    currency: ForeignCurrency
    aed_per_unit: Decimal = Field(gt=0, le=Decimal("100000"), decimal_places=8)


FileMoneyOut.model_rebuild()
