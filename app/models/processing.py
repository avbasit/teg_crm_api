"""Processing & Tracking: stage lists, processing files and what hangs off them (0029-0035)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.pii import EncryptedDate, EncryptedText
from app.models.base import Base, TimestampMixin, UuidPrimaryKeyMixin
from app.models.configuration import Program, ProgramRoute, StaffLocation
from app.models.identity import User


def _fk(target: str, **kwargs: Any) -> Any:
    return mapped_column(UUID(as_uuid=True), ForeignKey(target, **kwargs))


class StageTemplate(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One version of a programme's stage list."""

    __tablename__ = "stage_templates"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    version: Mapped[int] = mapped_column(Integer)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")

    stages: Mapped[list["TemplateStage"]] = relationship(
        lazy="selectin", order_by="TemplateStage.position", cascade="all, delete-orphan"
    )


class TemplateStage(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A stage in a stage list."""

    __tablename__ = "stage_template_stages"

    template_id: Mapped[uuid.UUID] = _fk("stage_templates.id", ondelete="CASCADE")
    position: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(Text)
    expected_days: Mapped[int | None] = mapped_column(SmallInteger)
    expected_unit: Mapped[str] = mapped_column(Text, default="days")
    is_mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    client_label: Mapped[str | None] = mapped_column(Text)
    exit_criteria: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    partner_milestone: Mapped[str | None] = mapped_column(Text)
    task_title: Mapped[str | None] = mapped_column(Text)
    task_due_days: Mapped[int | None] = mapped_column(SmallInteger)
    notify: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    documents_verified: Mapped[bool] = mapped_column(Boolean, default=False)


class FileCounter(Base):
    """Last file number used per category code and year."""

    __tablename__ = "processing_file_counters"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), primary_key=True
    )
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    year: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, default=0)


class ProcessingFile(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One application being processed."""

    __tablename__ = "processing_files"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    file_number: Mapped[str] = mapped_column(Text)
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    route_id: Mapped[uuid.UUID | None] = _fk("program_routes.id")
    stage_template_id: Mapped[uuid.UUID] = _fk("stage_templates.id")
    current_stage_id: Mapped[uuid.UUID | None] = _fk("stage_template_stages.id")
    stage_entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, default="active")
    office_id: Mapped[uuid.UUID | None] = _fk("staff_locations.id")
    lead_id: Mapped[uuid.UUID | None] = _fk("leads.id")
    contact_id: Mapped[uuid.UUID | None] = _fk("contacts.id")
    client_name: Mapped[str] = mapped_column(Text)
    sales_owner_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    case_manager_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    partner_id: Mapped[uuid.UUID | None] = _fk("partners.id")
    agent_of_record: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(Text, default="normal")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_submission_date: Mapped[date | None] = mapped_column(Date)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    stage_due_on: Mapped[date | None] = mapped_column(Date)
    deal_won_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    legacy_ref: Mapped[str | None] = mapped_column(Text)
    drive_folder_id: Mapped[str | None] = mapped_column(Text)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_seconds: Mapped[int] = mapped_column(BigInteger, default=0)
    payments_folder_id: Mapped[str | None] = mapped_column(Text)
    finance_signed_off_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finance_signed_off_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    archived_documents: Mapped[int | None] = mapped_column(Integer)
    renewal_of_file_id: Mapped[uuid.UUID | None] = _fk("processing_files.id", ondelete="SET NULL")
    business_entity_id: Mapped[uuid.UUID | None] = _fk("business_entities.id", ondelete="SET NULL")

    program: Mapped[Program] = relationship(lazy="joined")
    route: Mapped[ProgramRoute | None] = relationship(lazy="joined")
    office: Mapped[StaffLocation | None] = relationship(lazy="joined")
    template: Mapped[StageTemplate] = relationship(lazy="joined")
    current_stage: Mapped[TemplateStage | None] = relationship(lazy="joined")
    sales_owner: Mapped[User | None] = relationship(
        lazy="joined", foreign_keys=[sales_owner_user_id]
    )
    case_manager: Mapped[User | None] = relationship(
        lazy="joined", foreign_keys=[case_manager_user_id]
    )
    staff: Mapped[list["FileStaff"]] = relationship(lazy="selectin", cascade="all, delete-orphan")


class FileStaff(Base):
    """A support staff member named on a file."""

    __tablename__ = "processing_file_staff"

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("processing_files.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped[User] = relationship(lazy="joined")


class Applicant(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """The main applicant or a dependant on a file."""

    __tablename__ = "applicants"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    contact_id: Mapped[uuid.UUID | None] = _fk("contacts.id")
    full_name: Mapped[str] = mapped_column(Text)
    relationship_: Mapped[str] = mapped_column("relationship", Text)
    date_of_birth: Mapped[date | None] = mapped_column(EncryptedDate)
    """Encrypted at rest (PR-SEC2)."""
    nationality: Mapped[str | None] = mapped_column(String(2))
    passport_number: Mapped[str | None] = mapped_column(EncryptedText)
    """Encrypted at rest; search with ``passport_hash``."""
    passport_hash: Mapped[str | None] = mapped_column(Text)
    passport_expiry: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    """When the visa, residence card or passport issued to them expires (renewals)."""
    is_included: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(SmallInteger, default=0)
    drive_folder_id: Mapped[str | None] = mapped_column(Text)


class StageMove(UuidPrimaryKeyMixin, Base):
    """One stage move on a file."""

    __tablename__ = "stage_history"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    from_stage_id: Mapped[uuid.UUID | None] = _fk("stage_template_stages.id")
    to_stage_id: Mapped[uuid.UUID] = _fk("stage_template_stages.id")
    kind: Mapped[str] = mapped_column(Text)
    moved_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    moved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    days_in_previous: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text)
    override_reason: Mapped[str | None] = mapped_column(Text)
    checked: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)

    moved_by: Mapped[User | None] = relationship(lazy="joined")


class AuthorityReference(UuidPrimaryKeyMixin, Base):
    """A government number on a file."""

    __tablename__ = "authority_references"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    kind: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    issued_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FileActivity(UuidPrimaryKeyMixin, Base):
    """A file timeline entry."""

    __tablename__ = "file_activities"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    type: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    visibility: Mapped[str] = mapped_column(Text, default="internal")
    target_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    notified_user_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[User | None] = relationship(lazy="joined", foreign_keys=[user_id])


class DocumentRequirement(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One document on a programme's checklist."""

    __tablename__ = "document_requirements"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    position: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    applies_to: Mapped[str] = mapped_column(Text)
    is_required: Mapped[bool] = mapped_column(Boolean, default=True)
    validity_count: Mapped[int | None] = mapped_column(SmallInteger)
    validity_unit: Mapped[str | None] = mapped_column(Text)
    needs_apostille: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_translation: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_certified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_passport: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FileDocument(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A document on a file, for one applicant (or once per file)."""

    __tablename__ = "file_documents"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    applicant_id: Mapped[uuid.UUID | None] = _fk("applicants.id", ondelete="CASCADE")
    requirement_id: Mapped[uuid.UUID | None] = _fk("document_requirements.id")
    name: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    is_required: Mapped[bool] = mapped_column(Boolean, default=True)
    validity_count: Mapped[int | None] = mapped_column(SmallInteger)
    validity_unit: Mapped[str | None] = mapped_column(Text)
    needs_apostille: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_translation: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_certified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_passport: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(Text, default="requested")
    status_reason: Mapped[str | None] = mapped_column(Text)
    is_apostilled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_translated: Mapped[bool] = mapped_column(Boolean, default=False)
    is_certified: Mapped[bool] = mapped_column(Boolean, default=False)
    original_seen: Mapped[bool] = mapped_column(Boolean, default=False)
    issued_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    verified_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sort_order: Mapped[int] = mapped_column(SmallInteger, default=0)
    created_from: Mapped[str] = mapped_column(Text, default="checklist")
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    verified_by: Mapped[User | None] = relationship(
        lazy="joined", foreign_keys=[verified_by_user_id]
    )


class DocumentVersion(UuidPrimaryKeyMixin, Base):
    """One upload of a file document (the file itself is in Google Drive)."""

    __tablename__ = "file_document_versions"

    document_id: Mapped[uuid.UUID] = _fk("file_documents.id", ondelete="CASCADE")
    version: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(Text, default="pending")
    drive_folder_id: Mapped[str] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    md5: Mapped[str | None] = mapped_column(Text)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    uploaded_by_partner_user_id: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    uploaded_by: Mapped[User | None] = relationship(lazy="joined")


class AuthorityQuery(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A request for evidence (or other query) from a government authority."""

    __tablename__ = "authority_queries"

    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    received_on: Mapped[date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(Text)
    response_due_on: Mapped[date | None] = mapped_column(Date)
    responded_on: Mapped[date | None] = mapped_column(Date)
    outcome: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PushSubscription(UuidPrimaryKeyMixin, Base):
    """A browser or phone a user allowed to receive alerts on (web push)."""

    __tablename__ = "push_subscriptions"

    user_id: Mapped[uuid.UUID] = _fk("users.id", ondelete="CASCADE")
    endpoint: Mapped[str] = mapped_column(Text)
    p256dh: Mapped[str] = mapped_column(Text)
    auth: Mapped[str] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PushSent(Base):
    """A bell item already sent to a user's phones (each goes once)."""

    __tablename__ = "push_sent"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FeeTemplateItem(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One payment in a programme's fee template (route empty = every route)."""

    __tablename__ = "fee_template_items"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    route_id: Mapped[uuid.UUID | None] = _fk("program_routes.id")
    position: Mapped[int] = mapped_column(SmallInteger)
    type: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    due_days: Mapped[int | None] = mapped_column(SmallInteger)
    before_stage: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FilePayment(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A payment (or refund) on a processing file."""

    __tablename__ = "file_payments"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    template_item_id: Mapped[uuid.UUID | None] = _fk("fee_template_items.id")
    kind: Mapped[str] = mapped_column(Text, default="charge")
    type: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    due_on: Mapped[date | None] = mapped_column(Date)
    before_stage: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    paid_on: Mapped[date | None] = mapped_column(Date)
    method: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    refund_of_id: Mapped[uuid.UUID | None] = _fk("file_payments.id")
    reason: Mapped[str | None] = mapped_column(Text)
    decided_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    proof_status: Mapped[str | None] = mapped_column(Text)
    proof_folder_id: Mapped[str | None] = mapped_column(Text)
    proof_drive_file_id: Mapped[str | None] = mapped_column(Text)
    proof_file_name: Mapped[str | None] = mapped_column(Text)
    proof_mime_type: Mapped[str | None] = mapped_column(Text)
    proof_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    recorded_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FileCommission(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """Partner commission earned on a TEG fee payment (or clawed back on a TEG fee refund)."""

    __tablename__ = "file_commissions"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    partner_id: Mapped[uuid.UUID] = _fk("partners.id")
    payment_id: Mapped[uuid.UUID] = _fk("file_payments.id")
    annex_id: Mapped[uuid.UUID | None] = _fk("agreement_annexes.id")
    kind: Mapped[str] = mapped_column(Text)
    rate_type: Mapped[str] = mapped_column(Text)
    rate_value: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    """Negative for a clawback."""
    currency: Mapped[str] = mapped_column(String(3))
    due_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, default="accrued")
    approved_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_on: Mapped[date | None] = mapped_column(Date)
    method: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    paid_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    reversed_reason: Mapped[str | None] = mapped_column(Text)
    reversed_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FxRate(Base):
    """An exchange rate to AED for one day (api = fetched, manual = set by Finance)."""

    __tablename__ = "fx_rates"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    aed_per_unit: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    source: Mapped[str] = mapped_column(Text)
    set_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KycRecord(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """KYC/AML record of one applicant (PR-K1): checks, source of funds, risk, approvals."""

    __tablename__ = "kyc_records"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    file_id: Mapped[uuid.UUID] = _fk("processing_files.id", ondelete="CASCADE")
    applicant_id: Mapped[uuid.UUID] = _fk("applicants.id", ondelete="CASCADE")
    pep: Mapped[str | None] = mapped_column(Text)
    pep_notes: Mapped[str | None] = mapped_column(Text)
    sanctions: Mapped[str | None] = mapped_column(Text)
    sanctions_notes: Mapped[str | None] = mapped_column(Text)
    adverse_media: Mapped[str | None] = mapped_column(Text)
    adverse_media_notes: Mapped[str | None] = mapped_column(Text)
    screened_with: Mapped[str | None] = mapped_column(Text)
    source_of_funds: Mapped[str | None] = mapped_column(Text)
    source_of_wealth: Mapped[str | None] = mapped_column(Text)
    risk_rating: Mapped[str | None] = mapped_column(Text)
    risk_notes: Mapped[str | None] = mapped_column(Text)
    checked_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    checked_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, default="open")
    submitted_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    director_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    director_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returned_reason: Mapped[str | None] = mapped_column(Text)
    returned_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    drive_folder_id: Mapped[str | None] = mapped_column(Text)


class KycEvidence(UuidPrimaryKeyMixin, Base):
    """A screenshot or report behind a KYC record (the file itself is in Google Drive)."""

    __tablename__ = "kyc_evidence"

    record_id: Mapped[uuid.UUID] = _fk("kyc_records.id", ondelete="CASCADE")
    status: Mapped[str] = mapped_column(Text, default="pending")
    drive_folder_id: Mapped[str] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    md5: Mapped[str | None] = mapped_column(Text)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    uploaded_by: Mapped[User | None] = relationship(lazy="joined")


class ConsentForm(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A version of the client consent form (a draft until published)."""

    __tablename__ = "consent_forms"

    organization_id: Mapped[uuid.UUID] = _fk("organizations.id")
    version: Mapped[int] = mapped_column(SmallInteger)
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
