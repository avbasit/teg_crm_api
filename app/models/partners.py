"""B2B Collaborator Portal: partners, their logins, engagements, agreements and documents.

Partners are a separate account type from staff users: their own table, sessions,
tokens and cookie. Every partner query is filtered by ``partner_id`` server-side.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UuidPrimaryKeyMixin

ENGAGEMENT_TYPES = ("b2b_collaborator", "submission_agent")
ENGAGEMENT_LABEL = {
    "b2b_collaborator": "B2B Collaborator",
    "submission_agent": "TEG as Submission Agent",
}


def _org() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"))


def _fk(target: str) -> Mapped[Any]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(target))


class Partner(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One collaborator (company or individual)."""

    __tablename__ = "partners"

    organization_id: Mapped[uuid.UUID] = _org()
    code: Mapped[str] = mapped_column(Text)
    partner_type: Mapped[str | None] = mapped_column(Text)
    legal_name: Mapped[str | None] = mapped_column(Text)
    signatory_name: Mapped[str | None] = mapped_column(Text)
    contact_person_name: Mapped[str | None] = mapped_column(Text)
    contact_phone_e164: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(CITEXT)
    address: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(Text, default="draft")
    status_reason: Mapped[str | None] = mapped_column(Text)
    drive_folder_id: Mapped[str | None] = mapped_column(Text)
    drive_subfolders: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    """IDs of the KYC, Agreements and Clients subfolders."""
    declaration_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    termination_notice_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    termination_effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """End of the 30-day notice period."""
    terminated_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    termination_clients: Mapped[str | None] = mapped_column(Text)
    marketing_terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    marketing_terms_accepted_by: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    referral_code: Mapped[str | None] = mapped_column(CITEXT)
    bank_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    bank_details_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bank_details_by_partner_user_id: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    bank_details_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    """keep (clients stay credited) or release (handed back to TEG)."""


class PartnerUser(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """The partner's portal login."""

    __tablename__ = "partner_users"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    email: Mapped[str] = mapped_column(CITEXT)
    password_hash: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending_verification")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_login_count: Mapped[int] = mapped_column(SmallInteger, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    signup_ip: Mapped[str | None] = mapped_column(INET)


class PartnerSession(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A signed-in partner browser (only the token's hash is stored)."""

    __tablename__ = "partner_sessions"

    partner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partner_users.id", ondelete="CASCADE")
    )
    token_hash: Mapped[str] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)
    ip_address: Mapped[str | None] = mapped_column(INET)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartnerToken(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A one-time email link (verify email, reset password)."""

    __tablename__ = "partner_tokens"

    partner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partner_users.id", ondelete="CASCADE")
    )
    purpose: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartnerEngagement(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One engagement type a partner holds (B2B Collaborator / Submission Agent)."""

    __tablename__ = "partner_engagements"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    engagement_type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="draft")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartnerEngagementProgram(Base):
    """A programme an engagement covers."""

    __tablename__ = "partner_engagement_programs"

    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("partner_engagements.id", ondelete="CASCADE"),
        primary_key=True,
    )
    program_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("programs.id"), primary_key=True
    )
    added_by_annex_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgreementTemplate(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A versioned agreement template; clauses apply always / to companies / to individuals."""

    __tablename__ = "agreement_templates"

    organization_id: Mapped[uuid.UUID] = _org()
    engagement_type: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    clauses: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")


class PartnerDocument(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A file filed to the partner's Google Drive folder."""

    __tablename__ = "partner_documents"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    lead_id: Mapped[uuid.UUID | None] = _fk("leads.id")
    kind: Mapped[str] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    uploaded_by_partner_user_id: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    uploaded_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartnerAgreement(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A generated agreement for one engagement (new version when details change)."""

    __tablename__ = "partner_agreements"

    organization_id: Mapped[uuid.UUID] = _org()
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partner_engagements.id", ondelete="CASCADE")
    )
    template_id: Mapped[uuid.UUID] = _fk("agreement_templates.id")
    reference: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    generated_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    signed_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    countersigned_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    countersigned_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    reviewed_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending_signature")
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgreementAnnex(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """Annex 1 (commissions) of an agreement, and later amendments."""

    __tablename__ = "agreement_annexes"

    organization_id: Mapped[uuid.UUID] = _org()
    agreement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partner_agreements.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    reason: Mapped[str] = mapped_column(Text, default="original")
    generated_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    signed_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    countersigned_doc_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    status: Mapped[str] = mapped_column(Text, default="pending_signature")
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CommissionRate(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A commission rate: standard (no partner) or changed for one partner."""

    __tablename__ = "commission_rates"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    engagement_type: Mapped[str] = mapped_column(Text)
    component: Mapped[str] = mapped_column(Text, default="commission")
    """commission, or professional_fee (Professional Fee / Processing Fee)."""
    rate_type: Mapped[str] = mapped_column(Text)
    rate_value: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    changed_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")


class AgreementCommission(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A commission row frozen into an annex version."""

    __tablename__ = "agreement_commissions"

    annex_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agreement_annexes.id", ondelete="CASCADE")
    )
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    program_name: Mapped[str] = mapped_column(Text)
    rate_type: Mapped[str | None] = mapped_column(Text)
    rate_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    notes: Mapped[str | None] = mapped_column(Text)
    fee_rate_type: Mapped[str | None] = mapped_column(Text)
    fee_rate_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    fee_currency: Mapped[str | None] = mapped_column(String(3))
    fee_notes: Mapped[str | None] = mapped_column(Text)


class PartnerClientRegistration(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A client a partner registered: attributed to them, or a claim on an existing client."""

    __tablename__ = "partner_client_registrations"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    engagement_id: Mapped[uuid.UUID] = _fk("partner_engagements.id")
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    lead_id: Mapped[uuid.UUID | None] = _fk("leads.id")
    matched_lead_id: Mapped[uuid.UUID | None] = _fk("leads.id")
    name_match_lead_id: Mapped[uuid.UUID | None] = _fk("leads.id")
    client_name: Mapped[str] = mapped_column(Text)
    phone_e164: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(CITEXT)
    nationality: Mapped[str | None] = mapped_column(Text)
    residence_country: Mapped[str | None] = mapped_column(Text)
    budget_text: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    match_keys: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    outcome: Mapped[str] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    resolved_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    declaration_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    registered_by_partner_user_id: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    via: Mapped[str] = mapped_column(Text, default="partner")


class PartnerDocumentRequest(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """TEG asks the partner for a document about one of their clients."""

    __tablename__ = "partner_document_requests"

    organization_id: Mapped[uuid.UUID] = _org()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="open")
    document_id: Mapped[uuid.UUID | None] = _fk("partner_documents.id")
    requested_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MarketingMaterial(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A flyer or process flow PDF for one programme (stored on the B2B Shared Drive)."""

    __tablename__ = "marketing_materials"

    organization_id: Mapped[uuid.UUID] = _org()
    program_id: Mapped[uuid.UUID] = _fk("programs.id")
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    md5: Mapped[str | None] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    source: Mapped[str] = mapped_column(Text)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MarketingDownload(UuidPrimaryKeyMixin, Base):
    """A partner downloaded a piece of marketing material."""

    __tablename__ = "marketing_downloads"

    material_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("marketing_materials.id", ondelete="CASCADE")
    )
    partner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("partners.id", ondelete="CASCADE")
    )
    partner_user_id: Mapped[uuid.UUID | None] = _fk("partner_users.id")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmailLog(Base):
    """Outbound email log (Resend)."""

    __tablename__ = "email_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    organization_id: Mapped[uuid.UUID | None] = _fk("organizations.id")
    user_id: Mapped[uuid.UUID | None] = _fk("users.id")
    to_email: Mapped[str] = mapped_column(CITEXT)
    template: Mapped[str] = mapped_column(Text)
    provider_message_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="queued")
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
