"""Processing P8: management reports and Archive offline."""

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class Counts(BaseModel):
    """Files opened, submitted and closed by outcome in a period."""

    opened: int = 0
    submitted: int = 0
    completed: int = 0
    refused: int = 0
    withdrawn: int = 0


class MonthRow(Counts):
    """One month (``2026-07``)."""

    month: str


class GroupRow(Counts):
    """One programme or office: counts in the period, and files open now."""

    id: uuid.UUID | None
    name: str
    open_now: int = 0


class ReasonRow(BaseModel):
    """A refusal reason and how often it was given."""

    reason: str
    count: int


class Outcomes(BaseModel):
    """Decisions in the period."""

    completed: int
    refused: int
    withdrawn: int
    approval_rate: float | None = Field(
        description="Completed / (completed + refused); None when neither."
    )
    refusal_reasons: list[ReasonRow]


class Duration(BaseModel):
    """Average and median days over a number of files or moves."""

    count: int
    average_days: float | None
    median_days: float | None


class StageTime(Duration):
    """Days spent in one stage (moves out of it in the period)."""

    programme: str
    stage: str
    position: int


class NamedDuration(Duration):
    """A duration for one programme or person."""

    name: str


class WorkloadRow(BaseModel):
    """Open files of one case manager, now."""

    user_id: uuid.UUID | None
    name: str
    open: int
    on_hold: int
    submitted: int
    overdue: int
    high_priority: int


class MoneyRow(BaseModel):
    """Money in AED on the files opened in the period."""

    name: str
    files: int
    contracted: Decimal
    received: Decimal
    outstanding: Decimal


class Money(BaseModel):
    """Contracted vs received vs outstanding, in AED at the rate on each payment date."""

    total: MoneyRow
    by_programme: list[MoneyRow]
    by_office: list[MoneyRow]
    by_sales_owner: list[MoneyRow]
    missing_rates: list[str]


class PartnerReportRow(BaseModel):
    """One partner's files opened in the period."""

    partner_id: uuid.UUID
    name: str
    opened: int
    open_now: int
    completed: int
    refused: int
    withdrawn: int
    received: Decimal | None


class RenewalWindowRow(BaseModel):
    """Files due for renewal (from today), by programme; not yet renewed.

    ``within_60`` includes ``within_30``, and ``within_90`` includes both.
    """

    name: str
    expired: int = 0
    within_30: int = 0
    within_60: int = 0
    within_90: int = 0


class ReportOption(BaseModel):
    """A programme or office to filter by."""

    id: uuid.UUID
    name: str


class ProcessingReport(BaseModel):
    """`GET /processing/reports`: everything on the Reports page."""

    date_from: date
    date_to: date
    programmes: list[ReportOption]
    offices: list[ReportOption]
    months: list[MonthRow]
    by_programme: list[GroupRow]
    by_office: list[GroupRow]
    outcomes: Outcomes
    stage_times: list[StageTime]
    end_to_end: Duration
    end_to_end_by_programme: list[NamedDuration]
    handover: Duration
    handover_by_sales_owner: list[NamedDuration]
    workload: list[WorkloadRow]
    money: Money | None
    partners: list[PartnerReportRow]
    renewals: list[RenewalWindowRow] = Field(default_factory=list)
    """Renewals due in the next 30/60/90 days (and expired), first row "All programmes"."""
    can_export: bool


class ArchiveItem(BaseModel):
    """One file in the archive zip (fetched through the API in parts)."""

    path: str
    url: str
    mime_type: str
    size_bytes: int


class ArchivePack(BaseModel):
    """`GET /processing/files/{id}/archive`: what goes into the zip."""

    zip_name: str
    items: list[ArchiveItem]
    index_text: str


class ArchiveIn(BaseModel):
    """`POST /processing/files/{id}/archive`: the zip was saved; move the documents out of Drive."""

    item_count: int = Field(ge=0)
