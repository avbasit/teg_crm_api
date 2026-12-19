"""Processing & Tracking: stage lists, processing files and what hangs off them (0029, 0030)."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
    is_mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    client_label: Mapped[str | None] = mapped_column(Text)
    exit_criteria: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    partner_milestone: Mapped[str | None] = mapped_column(Text)
    task_title: Mapped[str | None] = mapped_column(Text)
    task_due_days: Mapped[int | None] = mapped_column(SmallInteger)
    notify: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)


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
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    nationality: Mapped[str | None] = mapped_column(String(2))
    passport_number: Mapped[str | None] = mapped_column(Text)
    passport_expiry: Mapped[date | None] = mapped_column(Date)
    is_included: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(SmallInteger, default=0)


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
