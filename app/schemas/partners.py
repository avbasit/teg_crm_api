"""B2B Collaborator Portal: partner sign-in, the application, and the staff pages."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ApiModel
from app.schemas.processing_partner import PartnerFile

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
PartnerType = Literal["company", "individual"]
EngagementType = Literal["b2b_collaborator", "submission_agent"]
UploadKind = Literal["trade_licence", "signatory_id", "id_passport", "agreement_signed"]
MimeType = Literal["application/pdf", "image/jpeg", "image/png"]


# --- Partner auth ------------------------------------------------------------------------------


class PartnerSignup(BaseModel):
    """Step 1: the login."""

    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class PartnerLogin(BaseModel):
    """Sign in."""

    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class TokenIn(BaseModel):
    """A token from an email link."""

    token: str = Field(min_length=10, max_length=200)


class EmailIn(BaseModel):
    """An email address (resend verification, forgot password)."""

    email: str = Field(max_length=254)


class ResetIn(BaseModel):
    """A new password from a reset link."""

    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class CalculatorLinkOut(BaseModel):
    """A 60-second link into the partner calculators (the token is in the URL fragment)."""

    url: str


class PartnerMe(BaseModel):
    """The signed-in partner."""

    email: str
    partner_id: uuid.UUID
    code: str
    name: str | None
    partner_type: PartnerType | None
    status: str


# --- Application -------------------------------------------------------------------------------


class Address(BaseModel):
    """Company or residential address."""

    line1: str | None = Field(default=None, max_length=200)
    line2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    postcode: str | None = Field(default=None, max_length=30)


class ApplicationUpdate(BaseModel):
    """Any step of the application; only the fields sent are changed."""

    partner_type: PartnerType | None = None
    legal_name: str | None = Field(
        default=None, max_length=200, description="Company name, or full name of an individual."
    )
    signatory_name: str | None = Field(default=None, max_length=200)
    contact_person_name: str | None = Field(default=None, max_length=200)
    contact_phone: str | None = Field(default=None, max_length=40)
    contact_email: str | None = Field(default=None, max_length=254)
    address: Address | None = None
    engagements: dict[EngagementType, list[uuid.UUID]] | None = Field(
        default=None,
        description="Programme IDs per engagement type; an empty list removes that engagement.",
    )


class PartnerProgramOut(ApiModel):
    """A programme."""

    id: uuid.UUID
    code: str
    name: str
    country: str | None


class DocumentOut(ApiModel):
    """A stored partner file (served only through the API)."""

    id: uuid.UUID
    kind: str
    file_name: str
    mime_type: str
    size_bytes: int | None
    created_at: datetime
    replaced_at: datetime | None


class CommissionRow(BaseModel):
    """One Annex 1 row: the commission and the professional / processing fee."""

    program_name: str
    rate_type: str | None
    rate_value: Decimal | None
    currency: str | None
    notes: str | None
    fee_rate_type: str | None = None
    fee_rate_value: Decimal | None = None
    fee_currency: str | None = None
    fee_notes: str | None = None


class AgreementOut(BaseModel):
    """One agreement version."""

    id: uuid.UUID
    reference: str
    version: int
    status: str
    review_note: str | None
    generated_doc_id: uuid.UUID | None
    signed_doc_id: uuid.UUID | None
    countersigned_doc_id: uuid.UUID | None
    created_at: datetime
    reviewed_at: datetime | None = None
    commissions: list[CommissionRow] = []
    amendments: list["AnnexOut"] = Field(
        default=[],
        description="Annex 1 versions 2+, newest first (the partner sees executed ones only).",
    )


class EngagementOut(BaseModel):
    """An engagement with its programmes and agreements (current first)."""

    id: uuid.UUID
    engagement_type: EngagementType
    status: str
    activated_at: datetime | None
    programmes: list[PartnerProgramOut]
    agreement: AgreementOut | None
    history: list[AgreementOut] = []


class BankDetailsIn(BaseModel):
    """Bank account for commission payments (IBAN or account number required)."""

    account_name: str = Field(min_length=2, max_length=140)
    bank_name: str = Field(min_length=2, max_length=140)
    bank_country: str = Field(min_length=2, max_length=80)
    currency: str = Field(min_length=3, max_length=3)
    iban: str | None = Field(default=None, max_length=40)
    account_number: str | None = Field(default=None, max_length=40)
    swift: str = Field(min_length=8, max_length=14)
    branch_address: str | None = Field(default=None, max_length=300)


class BankDetailsOut(BaseModel):
    """Bank details (``masked``: account numbers show only the last four characters)."""

    account_name: str
    bank_name: str
    bank_country: str
    currency: str
    iban: str | None
    account_number: str | None
    swift: str
    branch_address: str | None
    masked: bool = False


class ApplicationOut(BaseModel):
    """The whole application as the partner sees it."""

    code: str
    status: str
    status_reason: str | None
    partner_type: PartnerType | None
    legal_name: str | None
    signatory_name: str | None
    contact_person_name: str | None
    contact_phone: str | None
    contact_email: str | None
    address: Address
    editable: bool
    missing: list[str]
    required_documents: list[str]
    documents: list[DocumentOut]
    engagements: list[EngagementOut]
    programmes: list[PartnerProgramOut]
    declaration_at: datetime | None
    submitted_at: datetime | None
    max_file_mb: int
    termination_effective_at: datetime | None = Field(
        default=None, description="When a terminated partnership ends (30 days' notice)."
    )
    referral_code: str | None = Field(
        default=None, description="Clients quote it when they contact TEG directly."
    )
    bank_details: BankDetailsOut | None = None
    bank_details_at: datetime | None = None


class UploadStart(BaseModel):
    """Announce a file before sending it to Google Drive."""

    kind: UploadKind
    file_name: str = Field(max_length=255)
    mime_type: MimeType
    size_bytes: int = Field(gt=0)
    agreement_id: uuid.UUID | None = None


class UploadTicketOut(BaseModel):
    """Where the browser sends the file (a Google Drive resumable upload address)."""

    document_id: uuid.UUID
    upload_url: str


class UploadComplete(BaseModel):
    """The Drive file ID Google returned after the upload."""

    drive_file_id: str = Field(min_length=1, max_length=200)
    agreement_id: uuid.UUID | None = None


class GenerateIn(BaseModel):
    """Step 6 declaration."""

    declaration: Literal[True]


# --- Staff -------------------------------------------------------------------------------------


class ApplicationRow(BaseModel):
    """One agreement, or Annex 1 amendment, in the Applications queue."""

    kind: Literal["agreement", "annex"] = "agreement"
    annex_id: uuid.UUID | None = None
    annex_version: int | None = None
    agreement_id: uuid.UUID
    reference: str
    version: int
    status: str
    engagement_type: EngagementType
    partner_id: uuid.UUID
    partner_code: str
    partner_name: str | None
    partner_type: PartnerType | None
    submitted_at: datetime | None
    updated_at: datetime


class EngagementBrief(BaseModel):
    """Engagement type and status."""

    engagement_type: EngagementType
    status: str


class PartnerRow(BaseModel):
    """One partner in the list."""

    id: uuid.UUID
    code: str
    legal_name: str | None
    partner_type: PartnerType | None
    status: str
    contact_email: str | None
    created_at: datetime
    submitted_at: datetime | None
    approved_at: datetime | None
    referral_code: str | None = None
    engagements: list[EngagementBrief]


class PartnerPage(BaseModel):
    """A page of partners."""

    items: list[PartnerRow]
    total: int


Component = Literal["commission", "professional_fee"]


class RateOut(BaseModel):
    """A rate: commission, or professional / processing fee."""

    program_id: uuid.UUID
    engagement_type: EngagementType
    component: Component = "commission"
    rate_type: Literal["percent", "fixed", "none", "tba"]
    rate_value: Decimal
    currency: str | None
    notes: str | None
    updated_at: datetime


class PartnerProfileOut(ApplicationOut):
    """A partner for TEG staff (the application plus login, dates and own rates)."""

    id: uuid.UUID
    login_email: str | None
    created_at: datetime
    approved_at: datetime | None
    rates: list[RateOut]


class ReasonIn(BaseModel):
    """A required reason (request changes, reject, suspend, terminate)."""

    reason: str = Field(min_length=3, max_length=2000)


class PartnerStatusIn(BaseModel):
    """Suspend, reactivate or terminate (terminate: Super Admin only, 30 days' notice)."""

    note: str | None = Field(default=None, max_length=2000, description="The reason (internal).")
    clients: Literal["keep", "release"] | None = Field(
        default=None,
        description="Terminate only: keep the partner's clients credited, or release them to TEG.",
    )


class NoteIn(BaseModel):
    """An optional note (approve, reactivate)."""

    note: str | None = Field(default=None, max_length=2000)


class CountersignStart(BaseModel):
    """Announce TEG's countersigned PDF."""

    file_name: str = Field(max_length=255)
    mime_type: MimeType
    size_bytes: int = Field(gt=0)


class CountersignComplete(BaseModel):
    """The Drive file ID of the countersigned PDF."""

    document_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)


class RateIn(BaseModel):
    """Set (or clear, with ``rate_type`` null) a rate."""

    program_id: uuid.UUID
    engagement_type: EngagementType
    component: Component = Field(
        default="commission", description="commission, or professional_fee (processing fee)."
    )
    rate_type: Literal["percent", "fixed", "none", "tba"] | None = Field(
        description="percent, fixed, none (no commission / no fee), tba (to be agreed; a "
        "partner's own rate only). null clears it (standard: to be agreed; partner: standard)."
    )
    rate_value: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Za-z]{3}$")
    notes: str | None = Field(default=None, max_length=300)


class RatesOut(BaseModel):
    """Standard rates and the programmes they cover."""

    programmes: list[PartnerProgramOut]
    rates: list[RateOut]


class ClauseIn(BaseModel):
    """One template clause."""

    heading: str | None = Field(default=None, max_length=200)
    applies: Literal["always", "company", "individual"] = "always"
    text: str = Field(default="", max_length=10000, description="Can be empty for a heading only.")


class TemplateIn(BaseModel):
    """A new template version."""

    engagement_type: EngagementType
    title: str = Field(min_length=1, max_length=200)
    clauses: list[ClauseIn] = Field(min_length=1, max_length=200)


class TemplateOut(ApiModel):
    """A template version."""

    id: uuid.UUID
    engagement_type: EngagementType
    version: int
    title: str
    clauses: list[ClauseIn]
    is_active: bool
    created_at: datetime


class B2BSettingsOut(BaseModel):
    """B2B settings and connection status."""

    protection_months: int
    max_file_mb: int
    drive_configured: bool
    drive_root_folder_id: str | None
    email_configured: bool
    email_from: str
    portal_url: str


class B2BSettingsUpdate(BaseModel):
    """Change B2B settings."""

    protection_months: int | None = Field(default=None, ge=1, le=60)
    max_file_mb: int | None = Field(default=None, ge=1, le=20)


class ConnectionCheckOut(BaseModel):
    """Result of the Drive and email check."""

    drive_ok: bool
    drive_detail: str
    email_ok: bool
    email_detail: str


# --- B2: client registration -------------------------------------------------------------------


class ClientRegister(BaseModel):
    """A client the partner registers (the consent declaration is required)."""

    full_name: str = Field(min_length=2, max_length=200)
    phone: str = Field(min_length=5, max_length=40, description="With the country code.")
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    nationality: str = Field(min_length=2, max_length=100)
    residence_country: str = Field(min_length=2, max_length=100)
    program_id: uuid.UUID
    engagement_id: uuid.UUID | None = Field(
        default=None, description="Required when the partner holds both engagements."
    )
    budget: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)
    consent: Literal[True] = Field(description="The client agreed to their details being shared.")


class PartnerClientOut(BaseModel):
    """A client in the partner's list (claims show only "already_registered")."""

    id: uuid.UUID
    client_name: str
    email: str | None
    phone: str | None
    programme: str
    engagement_type: EngagementType
    registered_at: datetime
    milestone: str | None = Field(default=None, description="Partner milestone (own clients).")
    status: Literal["registered", "already_registered", "released"]


class StaffClientRow(BaseModel):
    """A partner-registered lead for TEG staff."""

    lead_id: uuid.UUID
    full_name: str
    phone: str | None
    email: str | None
    programme: str | None
    status: str
    status_color: str
    owner: str | None
    partner_id: uuid.UUID
    partner_code: str
    partner_name: str | None
    engagement_type: EngagementType | None
    registered_at: datetime | None
    protected_until: datetime
    name_warning: bool = Field(description="Another active lead has exactly this name.")


class StaffClientPage(BaseModel):
    """A page of partner clients."""

    items: list[StaffClientRow]
    total: int


class ClaimOut(BaseModel):
    """A registration that matched an existing client."""

    id: uuid.UUID
    outcome: Literal["duplicate_partner", "duplicate_direct"]
    client_name: str
    phone: str | None
    email: str | None
    match_keys: list[str]
    programme: str
    engagement_type: EngagementType
    claimant_id: uuid.UUID
    claimant_code: str
    claimant_name: str | None
    claimed_at: datetime
    matched_lead_id: uuid.UUID | None
    matched_name: str | None
    matched_source: str | None
    matched_owner: str | None
    matched_since: datetime | None
    holder_code: str | None
    holder_name: str | None
    resolution: Literal["confirmed", "overridden"] | None
    resolution_reason: str | None
    resolved_at: datetime | None
    resolved_by: str | None


class ClaimResolve(BaseModel):
    """Keep the first holder, or give the client to the claimant (reason required)."""

    action: Literal["confirm", "override"]
    reason: str | None = Field(default=None, max_length=2000)


# --- B3: tracking, document requests, commissions, amendments --------------------------------

Milestone = Literal[
    "in_communication", "signed", "paid", "stage_1", "stage_2", "stage_3", "stage_4", "stage_5",
    "stage_6", "stage_7", "stage_8", "approved", "rejected", "withdrawn", "not_interested",
    "not_eligible", "not_paid",
]  # fmt: skip


class SharedEntry(BaseModel):
    """A timeline entry the partner sees (staff also see who made it)."""

    id: int
    type: str
    at: datetime
    milestone: str | None
    milestone_label: str | None
    message: str | None
    by: str | None = None


class DocumentRequestOut(BaseModel):
    """A document TEG asked the partner for."""

    id: uuid.UUID
    title: str
    note: str | None
    status: Literal["open", "fulfilled", "cancelled"]
    created_at: datetime
    fulfilled_at: datetime | None
    document_id: uuid.UUID | None
    file_name: str | None


class PartnerPanelOut(BaseModel):
    """The Partner section of a partner client's lead (staff)."""

    milestone: Milestone | None
    milestone_at: datetime | None
    allowed: list[Milestone]
    can_correct: bool
    notify: bool
    shared: list[SharedEntry]
    requests: list[DocumentRequestOut]


class MilestoneIn(BaseModel):
    """Move the client to a milestone, with an optional message for the partner."""

    milestone: Milestone
    message: str | None = Field(default=None, max_length=2000)


class SharedUpdateIn(BaseModel):
    """A message for the partner."""

    message: str = Field(min_length=2, max_length=2000)


class DocumentRequestIn(BaseModel):
    """Ask the partner for a document."""

    title: str = Field(min_length=2, max_length=200)
    note: str | None = Field(default=None, max_length=2000)


class PartnerClientDetail(BaseModel):
    """One client in the Partner Portal."""

    id: uuid.UUID
    client_name: str
    email: str | None
    phone: str | None
    registered_at: datetime
    attributed: bool
    milestone: Milestone | None
    milestone_label: str | None
    milestone_at: datetime | None
    notify: bool
    timeline: list[SharedEntry]
    requests: list[DocumentRequestOut]
    files: list[PartnerFile] = []


class NotifyIn(BaseModel):
    """Emails about this client on or off."""

    notify: bool


class FileStart(BaseModel):
    """Announce a file (a requested document or a signed annex)."""

    file_name: str = Field(max_length=255)
    mime_type: MimeType
    size_bytes: int = Field(gt=0)


class FileComplete(BaseModel):
    """The Drive file ID Google returned."""

    document_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)


class DashboardUpdate(SharedEntry):
    """A recent update, with its client."""

    client_id: uuid.UUID
    client_name: str


class PartnerDashboard(BaseModel):
    """Partner Portal home: clients by milestone, open requests, recent updates."""

    counts: dict[str, int]
    clients: int
    open_requests: int
    recent: list[DashboardUpdate]


class AnnexRowOut(CommissionRow):
    """One programme in an Annex 1 version."""


class AnnexOut(BaseModel):
    """One Annex 1 version."""

    id: uuid.UUID
    version: int
    reason: str
    reason_label: str
    status: str
    effective_from: datetime | None
    created_at: datetime
    generated_doc_id: uuid.UUID | None
    signed_doc_id: uuid.UUID | None
    countersigned_doc_id: uuid.UUID | None
    rows: list[AnnexRowOut]


class EngagementCommissions(BaseModel):
    """The Commissions tab for one active engagement."""

    engagement_id: uuid.UUID
    engagement_type: EngagementType
    agreement_id: uuid.UUID
    reference: str
    in_force: AnnexOut | None
    pending: AnnexOut | None
    versions: list[AnnexOut]
    programmes: list[dict[str, Any]]


class ProgrammesRequest(BaseModel):
    """Programmes to add to an engagement (issues an Annex 1 amendment)."""

    program_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)


class OptionalReasonIn(BaseModel):
    """A reason (required to send back or reject)."""

    reason: str | None = Field(default=None, max_length=2000)


for _model in (AgreementOut, EngagementOut, ApplicationOut, PartnerProfileOut):
    _model.model_rebuild()


# --- Marketing material ------------------------------------------------------------------------

MarketingKind = Literal["flyer", "process_flow", "document_checklist"]


class MarketingMaterialOut(BaseModel):
    """A flyer or process flow PDF."""

    id: uuid.UUID
    kind: MarketingKind
    title: str
    file_name: str
    size_bytes: int | None
    source: Literal["upload", "drive"]
    updated_at: datetime
    downloads: int = 0


class MarketingProgrammeOut(BaseModel):
    """A programme and its material."""

    id: uuid.UUID
    name: str
    folder_url: str | None = None
    materials: list[MarketingMaterialOut]


class StaffMarketingOut(BaseModel):
    """`GET /b2b/marketing`: every programme's material (Drive is checked first)."""

    synced_at: datetime | None
    problem: str | None
    folder_url: str | None
    max_file_mb: int
    programmes: list[MarketingProgrammeOut]


class PartnerMarketingOut(BaseModel):
    """`GET /partner/marketing`: material for the partner's programmes."""

    terms: list[str]
    terms_accepted_at: datetime | None
    programmes: list[MarketingProgrammeOut]


class MarketingUploadStart(BaseModel):
    """Announce a PDF for a programme."""

    program_id: uuid.UUID
    kind: MarketingKind
    file_name: str = Field(max_length=255)
    mime_type: str = Field(max_length=100)
    size_bytes: int = Field(gt=0)


class MarketingUploadComplete(BaseModel):
    """The Drive file ID Google returned."""

    document_id: uuid.UUID
    drive_file_id: str = Field(min_length=1, max_length=200)


class DriveRelayOut(BaseModel):
    """Where a relayed upload stands (`PUT .../drive-relay`)."""

    done: bool
    file_id: str | None
    received: int


class ReferralCodeIn(BaseModel):
    """A referral code (3-12 letters and digits)."""

    code: str = Field(min_length=3, max_length=20)


class ReferralProgramme(BaseModel):
    """A programme the code can be used for."""

    id: uuid.UUID
    name: str


class ReferralLookupOut(BaseModel):
    """Who a referral code belongs to."""

    partner_id: uuid.UUID
    referral_code: str
    partner_code: str
    partner_name: str | None
    programmes: list[ReferralProgramme]


class ApplyReferralIn(BaseModel):
    """Credit a lead to the partner whose code the client quoted."""

    code: str = Field(min_length=3, max_length=20)
    program_id: uuid.UUID | None = Field(
        default=None, description="Needed when the lead has no programme yet."
    )


class ApplyReferralOut(BaseModel):
    """``credited``, or ``claim`` when another partner already holds the client."""

    outcome: Literal["credited", "claim"]
    partner_name: str | None
    referral_code: str
