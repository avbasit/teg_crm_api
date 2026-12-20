"""Business Formation: companies TEG formed for its clients (renewal, CT and VAT dates)."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import CITEXT, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UuidPrimaryKeyMixin
from app.models.leads import Lead


class BusinessEntity(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One company formed for a client; a client (lead) can have several."""

    __tablename__ = "business_entities"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id")
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE")
    )
    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("contacts.id")
    )
    client_name: Mapped[str] = mapped_column(Text)
    company_name: Mapped[str] = mapped_column(Text)
    phone_e164: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(CITEXT)
    residential_address: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(String(2))
    city: Mapped[str] = mapped_column(Text)
    jurisdiction_type: Mapped[str] = mapped_column(Text)
    jurisdiction_name: Mapped[str] = mapped_column(Text)
    registration_date: Mapped[date] = mapped_column(Date)
    renewal_date: Mapped[date] = mapped_column(Date)
    ct_registered_by_teg: Mapped[bool] = mapped_column(Boolean)
    vat_registered_by_teg: Mapped[bool] = mapped_column(Boolean)
    ct_filing_date: Mapped[date | None] = mapped_column(Date)
    vat_first_filing_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, default="active")
    liquidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    liquidated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    remarks: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    lead: Mapped[Lead] = relationship(lazy="joined")


class ComplianceEvent(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """One renewal / CT filing / VAT filing cycle of a company (open until done or closed)."""

    __tablename__ = "compliance_events"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id")
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("business_entities.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(Text)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, default="open")
    outcome: Mapped[str | None] = mapped_column(Text)
    skip_reason: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )

    entity: Mapped[BusinessEntity] = relationship(lazy="joined")


class Alert(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A pop-up alert for one person (bell, pop-up queue, escalation), from any module.

    Business Formation alerts are the reminder phases of a compliance cycle (``event_id``,
    e.g. phase "2_months", released on ``fire_on``). Other modules name what the alert is
    about with ``subject_type`` / ``subject_id`` (e.g. a processing file).
    """

    __tablename__ = "alerts"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id")
    )
    source: Mapped[str] = mapped_column(Text, default="business_formation")
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("compliance_events.id", ondelete="CASCADE")
    )
    subject_type: Mapped[str | None] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    phase: Mapped[str] = mapped_column(Text)
    level: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(Text)
    fire_on: Mapped[date] = mapped_column(Date)
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    escalation_step: Mapped[int] = mapped_column(SmallInteger, default=0)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snooze_reason: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    alert_key: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )

    event: Mapped[ComplianceEvent | None] = relationship(lazy="joined")
