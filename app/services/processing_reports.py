"""Processing P8 part 1: the management reports (Processing › Reports) and their Excel file.

Who: ``processing.reports`` V (Super Admin, Administrator, Head of Processing, Finance) sees
every file of the organisation; X downloads Excel (logged as an export). The money section
needs ``processing.payments`` V as well.

Filters: a period (default the last 12 months), a programme and an office. In the period:

* **Activity by month**: files opened (opened date), submitted (moved to *Submitted*), and
  closed as completed, refused or withdrawn (closing date). Months are Dubai months.
* **Outcomes**: approval rate = completed / (completed + refused), and refusal reasons.
* **Stage times**: days spent in each stage, from the moves out of it in the period.
* **End to end**: opened to completed, for files completed in the period.
* **Hand-over**: deal won to file opened, for files opened in the period.
* **Money** and **partners**: the files opened in the period.

**Workload** is now, not the period: open files per case manager.
"""

import io
import statistics
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.configuration import Program, StaffLocation
from app.models.partners import Partner
from app.models.processing import (
    FileActivity,
    FilePayment,
    ProcessingFile,
    StageMove,
    TemplateStage,
)
from app.schemas.processing_reports import (
    Duration,
    GroupRow,
    Money,
    MoneyRow,
    MonthRow,
    NamedDuration,
    Outcomes,
    PartnerReportRow,
    ProcessingReport,
    ReasonRow,
    RenewalWindowRow,
    ReportOption,
    StageTime,
    WorkloadRow,
)
from app.services import processing_alerts, processing_money
from app.services.access import CurrentUser
from app.services.processing_service import CLOSED, HEAD_OFFICE_TZ

MENU = "processing.reports"
OUTCOMES = ("completed", "refused", "withdrawn")
ZERO = Decimal("0.00")


@dataclass
class Filters:
    """The report's filters."""

    date_from: date
    date_to: date
    program_id: uuid.UUID | None = None
    office_id: uuid.UUID | None = None


def default_period(today: date) -> tuple[date, date]:
    """The last 12 months, from the first of the month 11 months ago to today."""
    first = today.replace(day=1)
    month = first.month - 11
    year = first.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, 1), today


def _local_day(value: datetime) -> date:
    return value.astimezone(HEAD_OFFICE_TZ).date()


def _bounds(filters: Filters) -> tuple[datetime, datetime]:
    start = datetime.combine(filters.date_from, time.min, HEAD_OFFICE_TZ)
    end = datetime.combine(filters.date_to + timedelta(days=1), time.min, HEAD_OFFICE_TZ)
    return start, end


def _months(filters: Filters) -> list[str]:
    out, day = [], filters.date_from.replace(day=1)
    while day <= filters.date_to:
        out.append(f"{day:%Y-%m}")
        day = (day + timedelta(days=32)).replace(day=1)
    return out


def _duration(days: list[float]) -> tuple[int, float | None, float | None]:
    if not days:
        return 0, None, None
    return len(days), round(statistics.fmean(days), 1), round(statistics.median(days), 1)


def _days_between(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds() / 86400)


async def _files(
    session: AsyncSession, current: CurrentUser, filters: Filters
) -> list[ProcessingFile]:
    query = select(ProcessingFile).where(
        ProcessingFile.organization_id == current.organization_id,
        ProcessingFile.status != "draft",
    )
    if filters.program_id:
        query = query.where(ProcessingFile.program_id == filters.program_id)
    if filters.office_id:
        query = query.where(ProcessingFile.office_id == filters.office_id)
    return list((await session.scalars(query)).unique().all())


async def build(session: AsyncSession, current: CurrentUser, filters: Filters) -> ProcessingReport:
    """Every section of the Reports page."""
    files = await _files(session, current, filters)
    by_id = {f.id: f for f in files}
    start, end = _bounds(filters)

    def in_period(value: datetime | None) -> bool:
        return value is not None and start <= value < end

    opened = [f for f in files if in_period(f.opened_at)]
    closed = [f for f in files if f.status in OUTCOMES and in_period(f.closed_at)]
    closed_ids = {f.id for f in closed}
    submitted_at: dict[uuid.UUID, datetime] = {}
    if files:
        rows = await session.execute(
            select(FileActivity.file_id, FileActivity.occurred_at).where(
                FileActivity.file_id.in_(by_id),
                FileActivity.type == "status_changed",
                FileActivity.meta["to"].astext == "submitted",
                FileActivity.occurred_at >= start,
                FileActivity.occurred_at < end,
            )
        )
        for file_id, at in rows.all():
            submitted_at.setdefault(file_id, at)  # first submission in the period counts once

    # Activity by month and by programme / office.
    months = {m: MonthRow(month=m) for m in _months(filters)}
    programmes: dict[uuid.UUID, GroupRow] = {}
    offices: dict[uuid.UUID | None, GroupRow] = {}

    def group_rows(file: ProcessingFile) -> list[GroupRow]:
        prog = programmes.setdefault(
            file.program_id, GroupRow(id=file.program_id, name=file.program.name)
        )
        office = offices.setdefault(
            file.office_id,
            GroupRow(id=file.office_id, name=file.office.name if file.office else "No office"),
        )
        return [prog, office]

    def bump(file: ProcessingFile, at: datetime, field: str) -> None:
        month = months.get(f"{_local_day(at):%Y-%m}")
        for row in [month, *group_rows(file)]:
            if row is not None:
                setattr(row, field, getattr(row, field) + 1)

    for file in opened:
        bump(file, file.opened_at, "opened")
    for file_id, at in submitted_at.items():
        bump(by_id[file_id], at, "submitted")
    for file in closed:
        bump(file, file.closed_at, file.status)  # type: ignore[arg-type]
    for file in files:
        if file.status not in CLOSED:
            for row in group_rows(file):
                row.open_now += 1

    # Outcomes.
    done = Counter(f.status for f in closed)
    decided = done["completed"] + done["refused"]
    reasons = Counter(
        (f.close_reason or "No reason given").strip() for f in closed if f.status == "refused"
    )
    outcomes = Outcomes(
        completed=done["completed"],
        refused=done["refused"],
        withdrawn=done["withdrawn"],
        approval_rate=round(done["completed"] / decided, 3) if decided else None,
        refusal_reasons=[ReasonRow(reason=r, count=c) for r, c in reasons.most_common()],
    )

    # Stage times: moves out of a stage in the period.
    stage_days: dict[tuple[str, str, int], list[float]] = defaultdict(list)
    if files:
        rows = await session.execute(
            select(StageMove.file_id, StageMove.days_in_previous, TemplateStage.name,
                   TemplateStage.position)
            .join(TemplateStage, TemplateStage.id == StageMove.from_stage_id)
            .where(
                StageMove.file_id.in_(by_id),
                StageMove.moved_at >= start,
                StageMove.moved_at < end,
                StageMove.days_in_previous.is_not(None),
            )
        )  # fmt: skip
        for file_id, days, stage, position in rows.all():
            stage_days[(by_id[file_id].program.name, stage, position)].append(float(days))
    stage_times = []
    for (programme, stage, position), days in sorted(stage_days.items()):
        count, average, median = _duration(days)
        stage_times.append(
            StageTime(
                programme=programme,
                stage=stage,
                position=position,
                count=count,
                average_days=average,
                median_days=median,
            )
        )
    stage_times.sort(key=lambda s: (s.programme, s.position))

    # End to end (completed in the period) and hand-over (opened in the period).
    completed = [f for f in closed if f.status == "completed"]
    end_days = [_days_between(f.opened_at, f.closed_at) for f in completed if f.closed_at]
    per_programme: dict[str, list[float]] = defaultdict(list)
    for f in completed:
        if f.closed_at:
            per_programme[f.program.name].append(_days_between(f.opened_at, f.closed_at))
    handover: dict[str, list[float]] = defaultdict(list)
    all_handover: list[float] = []
    for f in opened:
        if f.deal_won_at:
            days = _days_between(f.deal_won_at, f.opened_at)
            all_handover.append(days)
            handover[f.sales_owner.full_name if f.sales_owner else "No sales owner"].append(days)

    def named(groups: dict[str, list[float]]) -> list[NamedDuration]:
        out = []
        for name, days in sorted(groups.items()):
            count, average, median = _duration(days)
            out.append(
                NamedDuration(name=name, count=count, average_days=average, median_days=median)
            )
        return out

    def duration(days: list[float]) -> Duration:
        count, average, median = _duration(days)
        return Duration(count=count, average_days=average, median_days=median)

    # Workload: open files now, per case manager.
    today = datetime.now(HEAD_OFFICE_TZ).date()
    workload: dict[uuid.UUID | None, WorkloadRow] = {}
    for f in files:
        if f.status in CLOSED:
            continue
        row = workload.setdefault(
            f.case_manager_user_id,
            WorkloadRow(
                user_id=f.case_manager_user_id,
                name=f.case_manager.full_name if f.case_manager else "No case manager",
                open=0,
                on_hold=0,
                submitted=0,
                overdue=0,
                high_priority=0,
            ),
        )
        row.open += 1
        row.on_hold += f.status.startswith("on_hold")
        row.submitted += f.status in ("submitted", "decision_received")
        row.overdue += bool(f.stage_due_on and f.stage_due_on < today and not f.paused_at)
        row.high_priority += f.priority in ("high", "urgent")

    # Money and partners: files opened in the period.
    money = None
    received_by_file: dict[uuid.UUID, Decimal] = {}
    can_money = current.can(processing_money.PAY, "view")
    if can_money and opened:
        money, received_by_file = await _money(session, opened, today)

    partners: dict[uuid.UUID, PartnerReportRow] = {}
    partner_ids = {f.partner_id for f in files if f.partner_id}
    names = (
        {
            p.id: p.legal_name or p.code
            for p in (
                await session.scalars(select(Partner).where(Partner.id.in_(partner_ids)))
            ).all()
        }
        if partner_ids
        else {}
    )
    for f in files:
        if not f.partner_id:
            continue
        row = partners.setdefault(
            f.partner_id,
            PartnerReportRow(
                partner_id=f.partner_id,
                name=names.get(f.partner_id, "Partner"),
                opened=0,
                open_now=0,
                completed=0,
                refused=0,
                withdrawn=0,
                received=ZERO if can_money else None,
            ),
        )
        row.open_now += f.status not in CLOSED
        if in_period(f.opened_at):
            row.opened += 1
            if row.received is not None:
                row.received += received_by_file.get(f.id, ZERO)
        if f.id in closed_ids:
            setattr(row, f.status, getattr(row, f.status) + 1)

    return ProcessingReport(
        date_from=filters.date_from,
        date_to=filters.date_to,
        programmes=await _programmes(session, current),
        offices=await _offices(session, current),
        months=list(months.values()),
        by_programme=sorted(programmes.values(), key=lambda r: r.name),
        by_office=sorted(offices.values(), key=lambda r: r.name),
        outcomes=outcomes,
        stage_times=stage_times,
        end_to_end=duration(end_days),
        end_to_end_by_programme=named(per_programme),
        handover=duration(all_handover),
        handover_by_sales_owner=named(handover),
        workload=sorted(workload.values(), key=lambda r: (-r.open, r.name)),
        money=money,
        partners=sorted(
            [p for p in partners.values() if p.opened or p.open_now],
            key=lambda r: (-r.opened, r.name),
        ),
        renewals=await _renewals(session, current, filters, today),
        can_export=current.can(MENU, "export"),
    )


async def _renewals(
    session: AsyncSession, current: CurrentUser, filters: Filters, today: date
) -> list[RenewalWindowRow]:
    """Files not yet renewed whose earliest valid-until date is within 90 days (or past)."""
    due = await processing_alerts.renewal_due(session, current.organization_id, today, 90)
    if not due:
        return []
    query = select(ProcessingFile).where(ProcessingFile.id.in_(list(due)))
    if filters.program_id:
        query = query.where(ProcessingFile.program_id == filters.program_id)
    if filters.office_id:
        query = query.where(ProcessingFile.office_id == filters.office_id)
    total = RenewalWindowRow(name="All programmes")
    rows: dict[str, RenewalWindowRow] = {}
    for file in (await session.scalars(query)).unique().all():
        first = due[file.id][0].valid_until
        assert first is not None  # noqa: S101 - filtered in the query
        left = (first - today).days
        row = rows.setdefault(file.program.name, RenewalWindowRow(name=file.program.name))
        for r in (total, row):
            if left < 0:
                r.expired += 1
            else:
                r.within_30 += left <= 30
                r.within_60 += left <= 60
                r.within_90 += 1
    if not rows:
        return []
    return [total, *sorted(rows.values(), key=lambda r: r.name)]


async def _programmes(session: AsyncSession, current: CurrentUser) -> list[ReportOption]:
    """Programmes that have files."""
    rows = await session.execute(
        select(Program.id, Program.name)
        .where(
            Program.organization_id == current.organization_id,
            Program.id.in_(
                select(ProcessingFile.program_id).where(
                    ProcessingFile.organization_id == current.organization_id
                )
            ),
        )
        .order_by(Program.name)
    )
    return [ReportOption(id=i, name=n) for i, n in rows.all()]


async def _offices(session: AsyncSession, current: CurrentUser) -> list[ReportOption]:
    rows = await session.execute(
        select(StaffLocation.id, StaffLocation.name)
        .where(
            StaffLocation.organization_id == current.organization_id,
            StaffLocation.is_active.is_(True),
        )
        .order_by(StaffLocation.sort_order, StaffLocation.name)
    )
    return [ReportOption(id=i, name=n) for i, n in rows.all()]


async def _money(
    session: AsyncSession, files: list[ProcessingFile], today: date
) -> tuple[Money, dict[uuid.UUID, Decimal]]:
    rates = await processing_money.load_rates(session)
    payments: dict[uuid.UUID, list[FilePayment]] = defaultdict(list)
    for p in (
        await session.scalars(
            select(FilePayment).where(
                FilePayment.file_id.in_([f.id for f in files]), FilePayment.deleted_at.is_(None)
            )
        )
    ).all():
        payments[p.file_id].append(p)
    groups: dict[str, dict[str, MoneyRow]] = {"programme": {}, "office": {}, "owner": {}}
    total = MoneyRow(name="All files", files=0, contracted=ZERO, received=ZERO, outstanding=ZERO)
    missing: set[str] = set()
    received: dict[uuid.UUID, Decimal] = {}
    for f in files:
        sums = processing_money.totals(payments.get(f.id, []), rates, today, with_net=False)
        missing.update(sums.missing_rates)
        received[f.id] = sums.received
        keys = {
            "programme": f.program.name,
            "office": f.office.name if f.office else "No office",
            "owner": f.sales_owner.full_name if f.sales_owner else "No sales owner",
        }
        for row in [total] + [
            groups[g].setdefault(
                name, MoneyRow(name=name, files=0, contracted=ZERO, received=ZERO, outstanding=ZERO)
            )
            for g, name in keys.items()
        ]:
            row.files += 1
            row.contracted += sums.contracted
            row.received += sums.received
            row.outstanding += sums.outstanding

    def ordered(rows: dict[str, MoneyRow]) -> list[MoneyRow]:
        return sorted(rows.values(), key=lambda r: (-r.contracted, r.name))

    return (
        Money(
            total=total,
            by_programme=ordered(groups["programme"]),
            by_office=ordered(groups["office"]),
            by_sales_owner=ordered(groups["owner"]),
            missing_rates=sorted(missing),
        ),
        received,
    )


# --- Excel -------------------------------------------------------------------------------------


def excel(report: ProcessingReport) -> bytes:
    """The report as an Excel workbook, one sheet per section."""
    from openpyxl import Workbook  # noqa: PLC0415 - only needed for downloads
    from openpyxl.styles import Font  # noqa: PLC0415

    book = Workbook()
    book.remove(book.active)
    bold = Font(bold=True)

    def sheet(title: str, header: list[str], rows: list[list[Any]]) -> None:
        ws = book.create_sheet(title)
        ws.append(header)
        for cell in ws[1]:
            cell.font = bold
        for row in rows:
            ws.append([float(v) if isinstance(v, Decimal) else v for v in row])
        for column in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in column)
            ws.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 50)
        ws.freeze_panes = "A2"

    counts = ["Opened", "Submitted", "Completed", "Refused", "Withdrawn"]

    def count_cells(r: Any) -> list[int]:
        return [r.opened, r.submitted, r.completed, r.refused, r.withdrawn]

    period = f"{report.date_from:%d %b %Y} to {report.date_to:%d %b %Y}"
    sheet("By month", ["Month", *counts], [[r.month, *count_cells(r)] for r in report.months])
    sheet(
        "By programme",
        ["Programme", *counts, "Open now"],
        [[r.name, *count_cells(r), r.open_now] for r in report.by_programme],
    )
    sheet(
        "By office",
        ["Office", *counts, "Open now"],
        [[r.name, *count_cells(r), r.open_now] for r in report.by_office],
    )
    o = report.outcomes
    sheet(
        "Outcomes",
        ["Period", "Completed", "Refused", "Withdrawn", "Approval rate"],
        [[period, o.completed, o.refused, o.withdrawn, o.approval_rate]],
    )
    sheet(
        "Refusal reasons",
        ["Reason", "Files"],
        [[r.reason, r.count] for r in o.refusal_reasons],
    )
    sheet(
        "Stage times",
        ["Programme", "Stage", "Moves", "Average days", "Median days"],
        [
            [s.programme, s.stage, s.count, s.average_days, s.median_days]
            for s in report.stage_times
        ],
    )
    sheet(
        "End to end",
        ["Programme", "Files completed", "Average days", "Median days"],
        [["All", report.end_to_end.count, report.end_to_end.average_days,
          report.end_to_end.median_days]]
        + [[r.name, r.count, r.average_days, r.median_days]
           for r in report.end_to_end_by_programme],
    )  # fmt: skip
    sheet(
        "Hand-over",
        ["Sales owner", "Files", "Average days", "Median days"],
        [["All", report.handover.count, report.handover.average_days, report.handover.median_days]]
        + [
            [r.name, r.count, r.average_days, r.median_days] for r in report.handover_by_sales_owner
        ],
    )
    sheet(
        "Workload",
        ["Case manager", "Open", "On hold", "Submitted", "Stage overdue", "High priority"],
        [[w.name, w.open, w.on_hold, w.submitted, w.overdue, w.high_priority]
         for w in report.workload],
    )  # fmt: skip
    if report.money:
        money_header = ["Name", "Files", "Contracted (AED)", "Received (AED)", "Outstanding (AED)"]

        def money_rows(rows: list[MoneyRow]) -> list[list[Any]]:
            return [[r.name, r.files, r.contracted, r.received, r.outstanding] for r in rows]

        sheet(
            "Money by programme",
            money_header,
            money_rows([report.money.total, *report.money.by_programme]),
        )
        sheet("Money by office", money_header, money_rows(report.money.by_office))
        sheet("Money by sales owner", money_header, money_rows(report.money.by_sales_owner))
    sheet(
        "Renewals",
        ["Programme", "Expired", "Within 30 days", "Within 60 days", "Within 90 days"],
        [[r.name, r.expired, r.within_30, r.within_60, r.within_90] for r in report.renewals],
    )
    partner_header = ["Partner", "Opened", "Open now", "Completed", "Refused", "Withdrawn"]
    if report.money:
        partner_header.append("Received (AED)")
    sheet(
        "Partners",
        partner_header,
        [[p.name, p.opened, p.open_now, p.completed, p.refused, p.withdrawn]
         + ([p.received] if report.money else []) for p in report.partners],
    )  # fmt: skip
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
