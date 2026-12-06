"""Business Formation: companies TEG formed for its clients (renewal, CT and VAT dates)."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, String, Text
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
