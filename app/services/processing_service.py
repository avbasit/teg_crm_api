"""Processing & Tracking, phase P1: processing files.

A file is opened from a won lead (or by hand for a client without one) on a programme that
has a stage list. It keeps that stage list's version for life.

Rights (menu ``processing.files``): view to read, create to open files, edit to work on
them (stages, applicants, references, details), assign to name case managers, override
stage rules, close and reopen files (Head of Processing and up). Anyone who can see a file
can add a note. Data scope ``own`` = files you manage, support or sold; ``team`` /
``subtree`` widen that to the people under you; ``all`` = every file.

Status is separate from the stage. Stage moves: forward needs the current stage's exit
criteria ticked and no mandatory stage skipped, otherwise an override with a reason;
optional stages are skipped freely; backward moves are allowed and logged.

Entering a stage (opening, moving) sets the stage due date and runs the stage's rules
(a task, notifications): see ``processing_rules``. A stage can also require every required
document to be verified first (P3); a Head of Processing can override that with a reason.

Opening a file, adding an applicant or changing one copies the programme's document
checklist onto the file (``processing_checklist``).
"""

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import Select, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import pii
from app.core.dates import add_months
from app.core.errors import conflict, forbidden, invalid, not_found
from app.core.phone import normalise_phone
from app.models.configuration import Program, ProgramRoute, StaffLocation
from app.models.identity import RoleMenuPermission, User
from app.models.leads import Activity, Contact, Lead, Task
from app.models.organization import Organization
from app.models.partners import Partner
from app.models.processing import (
    Applicant,
    AuthorityQuery,
    AuthorityReference,
    DocumentVersion,
    FileActivity,
    FileCounter,
    FileDocument,
    FileStaff,
    ProcessingFile,
    StageMove,
    StageTemplate,
    TemplateStage,
)
from app.repositories.audit_repository import add_audit_log
from app.schemas.processing import (
    ApplicantIn,
    ApplicantOut,
    ApplicantUpdate,
    AssignIn,
    FileAllowed,
    FileCreate,
    FileDetail,
    FileFields,
    FileListItem,
    FileOpen,
    FileStage,
    FileTaskIn,
    FileTaskOut,
    FileTaskUpdate,
    FileUpdate,
    LeadBrief,
    NamedRef,
    NoteIn,
    OfficeRef,
    ProcessingOptions,
    ProgramOption,
    ProgramRef,
    QueryIn,
    QueryOut,
    QueryUpdate,
    ReferenceIn,
    ReferenceOut,
    RouteOption,
    StaffOption,
    StageClock,
    StageMoveIn,
    StageRef,
    StatusIn,
    TimelineEntry,
)
from app.schemas.users import UserRef
from app.services import (
    partner_tracking_service,
    processing_alerts,
    processing_checklist,
    processing_rules,
    processing_sla,
)
from app.services.access import CurrentUser, visible_user_ids
from app.services.intake_service import now_utc
from app.services.lead_service import get_lead
from app.services.stage_template_service import current_template

MENU = "processing.files"
KYC_MENU = "processing.kyc"
SENSITIVE = ("passport_number", "date_of_birth")
HEAD_OFFICE_TZ = ZoneInfo("Asia/Dubai")
CATEGORY_CODES = {
    "cbi": "CBI",
    "rbi": "RBI",
    "business_visa": "BUS",
    "talent_visa": "TAL",
    "skilled": "SKL",
    "dnv": "DNV",
    "residency": "RES",
    "student": "STU",
    "visit_visa": "VIS",
    "company": "COM",
    "other": "OTH",
}
CLOSED = ("completed", "withdrawn", "refused", "cancelled")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("active", "cancelled"),
    "active": ("on_hold_client", "on_hold_compliance", "submitted", "withdrawn", "cancelled"),
    "on_hold_client": ("active", "withdrawn", "cancelled"),
    "on_hold_compliance": ("active", "withdrawn", "cancelled"),
    "submitted": ("decision_received", "on_hold_client", "on_hold_compliance", "withdrawn"),
    "decision_received": ("completed", "refused", "withdrawn"),
    **{status: ("active",) for status in CLOSED},
}
NEEDS_REASON = ("on_hold_client", "on_hold_compliance", "withdrawn", "refused", "cancelled")
STATUS_LABEL = {
    "draft": "Draft",
    "active": "Active",
    "on_hold_client": "On hold (client)",
    "on_hold_compliance": "On hold (compliance)",
    "submitted": "Submitted",
    "decision_received": "Decision received",
    "completed": "Completed",
    "withdrawn": "Withdrawn",
    "refused": "Refused",
    "cancelled": "Cancelled",
}


def file_number(code: str, year: int, number: int) -> str:
    """``TEG-CBI-2026-0142``."""
    return f"TEG-{code}-{year}-{number:04d}"


# --- Scope ---------------------------------------------------------------------------------


def _involving(user_ids: set[uuid.UUID]) -> Any:
    """Files where one of ``user_ids`` is the case manager, the sales owner or support."""
    return or_(
        ProcessingFile.case_manager_user_id.in_(user_ids),
        ProcessingFile.sales_owner_user_id.in_(user_ids),
        exists().where(FileStaff.file_id == ProcessingFile.id, FileStaff.user_id.in_(user_ids)),
    )


PARTNER_CLIENTS = "b2b.clients"


async def _scoped(session: AsyncSession, current: CurrentUser, query: Select[Any]) -> Select[Any]:
    """Files the caller may see: every Processing screen and file link goes through here.

    The Processing files scope decides whose files (own; reporting line for Sales Managers;
    all). Whoever may view Partner Clients (Partnerships Managers) also sees every file that
    came from a partner (decided 22 Dec 2026).
    """
    query = query.where(ProcessingFile.organization_id == current.organization_id)
    people = await visible_user_ids(session, current, MENU)
    if people is None:
        return query
    if current.can(PARTNER_CLIENTS, "view"):
        return query.where(or_(_involving(people), ProcessingFile.partner_id.is_not(None)))
    return query.where(_involving(people))


async def get_file(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID
) -> ProcessingFile:
    """A file inside the caller's scope (404 otherwise)."""
    query = await _scoped(
        session, current, select(ProcessingFile).where(ProcessingFile.id == file_id)
    )
    file = await session.scalar(query.execution_options(populate_existing=True))
    if file is None:
        raise not_found("Processing file")
    return file


def _can_edit(current: CurrentUser) -> bool:
    return current.can(MENU, "edit")


def _can_assign(current: CurrentUser) -> bool:
    return current.can(MENU, "assign")


def can_verify_documents(current: CurrentUser, file: ProcessingFile) -> bool:
    """Verify documents: the file's case manager or support staff, or Head of Processing and up."""
    if not (_can_edit(current) and file.status not in CLOSED):
        return False
    if _can_assign(current):
        return True
    me = current.user.id
    return file.case_manager_user_id == me or any(s.user_id == me for s in file.staff)


def _require_edit(current: CurrentUser) -> None:
    if not _can_edit(current):
        raise forbidden("You can view this file but not change it.")


def _open_file(file: ProcessingFile) -> None:
    if file.status in CLOSED:
        raise invalid(
            "file_closed", f"This file is {STATUS_LABEL[file.status].lower()}. Reopen it first."
        )


def not_archived(file: ProcessingFile) -> None:
    """Archive offline (P8): the documents are on TEG's hard drive, no longer in the CRM."""
    if file.archived_at is not None:
        day = file.archived_at.astimezone(HEAD_OFFICE_TZ).strftime("%d %b %Y")
        raise invalid(
            "archived_offline",
            f"This file's documents were archived offline on {day}. Find them on TEG's hard drive.",
        )


def _today() -> date:
    return now_utc().astimezone(HEAD_OFFICE_TZ).date()


# --- Views ---------------------------------------------------------------------------------


def _user(user: User | None) -> UserRef | None:
    return UserRef.model_validate(user) if user else None


def _days_since(moment: datetime, now: datetime) -> int:
    return max(0, (now - moment).days)


def _stage_ref(stage: TemplateStage | None) -> StageRef | None:
    if stage is None:
        return None
    return StageRef(
        id=stage.id,
        name=stage.name,
        position=stage.position,
        expected_days=stage.expected_days,
        expected_unit=stage.expected_unit,  # type: ignore[arg-type]
        client_label=stage.client_label,
    )


@dataclass
class _Extras:
    partners: dict[uuid.UUID, str]
    leads: dict[uuid.UUID, str]
    rules: dict[str, int | None]


async def _extras(session: AsyncSession, files: list[ProcessingFile]) -> _Extras:
    partner_ids = {f.partner_id for f in files if f.partner_id}
    lead_ids = {f.lead_id for f in files if f.lead_id}
    partners = (
        dict(
            (
                await session.execute(
                    select(Partner.id, func.coalesce(Partner.legal_name, Partner.code)).where(
                        Partner.id.in_(partner_ids)
                    )
                )
            ).all()
        )
        if partner_ids
        else {}
    )
    leads = (
        dict(
            (
                await session.execute(
                    select(Lead.id, Lead.full_name).where(
                        Lead.id.in_(lead_ids), Lead.deleted_at.is_(None)
                    )
                )
            ).all()
        )
        if lead_ids
        else {}
    )
    rules: dict[str, int | None] = processing_sla.DEFAULT_RULES
    if files:
        org = await session.get(Organization, files[0].organization_id)
        rules = processing_sla.rules_of(org.settings if org else None)
    return _Extras(partners=partners, leads=leads, rules=rules)


async def list_items(
    session: AsyncSession, files: list[ProcessingFile], now: datetime
) -> list[FileListItem]:
    """Files as list rows (used by At Risk)."""
    extras = await _extras(session, files)
    return [FileListItem(**_list_item(f, extras, now)) for f in files]


def _list_item(file: ProcessingFile, extras: _Extras, now: datetime) -> dict[str, Any]:
    stage = file.current_stage
    days = _days_since(file.stage_entered_at, now)
    today = processing_rules.local_date(now)
    return {
        "id": file.id,
        "file_number": file.file_number,
        "client_name": file.client_name,
        "program": ProgramRef(
            id=file.program.id,
            name=file.program.name,
            code=file.program.code,
            category=file.program.category,
        ),
        "route": NamedRef(id=file.route.id, name=file.route.name) if file.route else None,
        "office": OfficeRef.model_validate(file.office) if file.office else None,
        "status": file.status,
        "priority": file.priority,
        "current_stage": _stage_ref(stage),
        "stage_count": len(file.template.stages),
        "stage_entered_at": file.stage_entered_at,
        "days_in_stage": days,
        "stage_due_on": file.stage_due_on,
        "overdue": bool(
            file.stage_due_on is not None
            and file.status not in CLOSED
            and file.paused_at is None
            and today > file.stage_due_on
        ),
        "clock": StageClock(**vars(processing_sla.clock(file, now, extras.rules))),
        "case_manager": _user(file.case_manager),
        "sales_owner": _user(file.sales_owner),
        "partner": NamedRef(
            id=file.partner_id, name=extras.partners.get(file.partner_id, "Partner")
        )
        if file.partner_id
        else None,
        "lead": LeadBrief(id=file.lead_id, full_name=extras.leads[file.lead_id])
        if file.lead_id and file.lead_id in extras.leads
        else None,
        "opened_at": file.opened_at,
        "target_submission_date": file.target_submission_date,
        "closed_at": file.closed_at,
    }


def _can_hold(current: CurrentUser) -> bool:
    """Put a file on compliance hold or release it (``processing.kyc`` edit, P6)."""
    return current.can(KYC_MENU, "edit")


def allowed_statuses(current: CurrentUser, file: ProcessingFile) -> list[str]:
    """Statuses the caller may move the file to now.

    Only Compliance (``processing.kyc`` edit) puts a file on compliance hold or releases it,
    and they may do that without the right to edit files.
    """
    if file.archived_at is not None:
        return []  # archived offline: the documents are gone, so it stays closed
    options = TRANSITIONS.get(file.status, ())
    hold = _can_hold(current)
    if not _can_edit(current):
        if not hold:
            return []
        return [
            s
            for s in options
            if s == "on_hold_compliance" or (file.status == "on_hold_compliance" and s == "active")
        ]
    if not _can_assign(current):  # closing and reopening: Head of Processing and up
        options = tuple(s for s in options if s not in CLOSED and file.status not in CLOSED)
    if not hold:
        options = tuple(
            s
            for s in options
            if s != "on_hold_compliance"
            and not (file.status == "on_hold_compliance" and s == "active")
        )
    return list(options)


def _applicant_out(applicant: Applicant, file: ProcessingFile, today: date) -> ApplicantOut:
    months = file.program.min_passport_validity_months
    warning = False
    if applicant.passport_expiry and months:
        warning = applicant.passport_expiry < add_months(today, months)
    return ApplicantOut(
        id=applicant.id,
        contact_id=applicant.contact_id,
        full_name=applicant.full_name,
        relationship=applicant.relationship_,  # type: ignore[arg-type]
        date_of_birth=applicant.date_of_birth,
        nationality=applicant.nationality,
        passport_number=applicant.passport_number,
        passport_expiry=applicant.passport_expiry,
        passport_warning=warning,
        is_included=applicant.is_included,
        valid_until=applicant.valid_until,
    )


async def detail(session: AsyncSession, current: CurrentUser, file_id: uuid.UUID) -> FileDetail:
    """File 360: summary, stages, applicants, references and what the caller may do."""
    from app.services import (  # noqa: PLC0415 - they import this module
        processing_kyc,
        processing_money,
        processing_renewals,
    )

    file = await get_file(session, current, file_id)
    now = now_utc()
    extras = await _extras(session, [file])
    history = (
        await session.scalars(
            select(StageMove).where(StageMove.file_id == file.id).order_by(StageMove.moved_at)
        )
    ).all()
    entered: dict[uuid.UUID, datetime] = {}
    for move in history:
        entered[move.to_stage_id] = move.moved_at
    current_pos = file.current_stage.position if file.current_stage else 0
    stages = []
    for stage in file.template.stages:
        if stage.id == file.current_stage_id:
            state = "current"
        elif stage.position < current_pos:
            state = "done" if stage.id in entered else "skipped"
        else:
            state = "upcoming"
        stages.append(
            FileStage(
                id=stage.id,
                position=stage.position,
                name=stage.name,
                expected_days=stage.expected_days,
                is_mandatory=stage.is_mandatory,
                client_label=stage.client_label,
                exit_criteria=list(stage.exit_criteria),
                documents_verified=stage.documents_verified,
                state=state,  # type: ignore[arg-type]
                entered_at=entered.get(stage.id),
            )
        )
    applicants = (
        await session.scalars(
            select(Applicant)
            .where(Applicant.file_id == file.id)
            .order_by(Applicant.sort_order, Applicant.created_at)
        )
    ).all()
    references = (
        await session.scalars(
            select(AuthorityReference)
            .where(AuthorityReference.file_id == file.id)
            .order_by(AuthorityReference.created_at)
        )
    ).all()
    today = now.astimezone(HEAD_OFFICE_TZ).date()
    tasks = await _file_tasks(session, file.id, now)
    renewal, renewable = await processing_renewals.info(session, file, list(applicants))
    return FileDetail(
        **_list_item(file, extras, now),
        template_version=file.template.version,
        agent_of_record=file.agent_of_record,
        agent_of_record_required=file.program.agent_of_record_required,
        close_reason=file.close_reason,
        archived_at=file.archived_at,
        archived_documents=file.archived_documents,
        contact_id=file.contact_id,
        support_staff=[UserRef.model_validate(s.user) for s in file.staff],
        stages=stages,
        applicants=[_applicant_out(a, file, today) for a in applicants],
        references=[
            ReferenceOut(
                id=r.id,
                kind=r.kind,  # type: ignore[arg-type]
                value=r.value,
                issued_on=r.issued_on,
                notes=r.notes,
                created_at=r.created_at,
            )
            for r in references
        ],
        tasks=tasks,
        deal_won_at=file.deal_won_at,
        handover_days=processing_rules.handover_days(file),
        legacy_ref=file.legacy_ref,
        documents=await processing_checklist.file_progress(session, file.id),
        queries=await _queries(session, file.id, today),
        payment_gates=await processing_money.gates_waiting(session, file),
        kyc=await processing_kyc.summary(session, file, list(applicants)),
        renewal=renewal,
        needs_company=file.program.needs_company,
        company=await processing_renewals.company(session, file),
        allowed=FileAllowed(
            edit=_can_edit(current) and file.status not in CLOSED,
            assign=_can_assign(current),
            override=_can_assign(current),
            override_payments=processing_money.can_override_payments(current),
            verify=can_verify_documents(current, file),
            statuses=allowed_statuses(current, file),  # type: ignore[arg-type]
            kyc=current.can(KYC_MENU, "view"),
            archive=(
                current.can(MENU, "assign")
                and file.status in ("completed", "refused", "withdrawn")
                and file.archived_at is None
            ),
            valid_until=processing_renewals.can_set_valid_until(current, file),
            renewal=_can_edit(current) and renewable,
            company=_can_edit(current) and file.status not in ("refused", "withdrawn"),
        ),
    )


@dataclass
class ListFilters:
    """Filters of the file lists."""

    mine: bool = False
    program_id: uuid.UUID | None = None
    office_id: uuid.UUID | None = None
    case_manager_id: uuid.UUID | None = None
    partner_id: uuid.UUID | None = None
    status: str | None = None
    state: str | None = None
    """``open`` (not closed), ``closed`` or ``overdue``."""
    opened_from: date | None = None
    opened_to: date | None = None
    search: str | None = None
    limit: int = 50
    offset: int = 0


async def list_files(
    session: AsyncSession, current: CurrentUser, filters: ListFilters
) -> tuple[int, list[FileListItem]]:
    """Files in the caller's scope (My Files: only files they manage, support or sold)."""
    query = await _scoped(session, current, select(ProcessingFile))
    if filters.mine:
        query = query.where(_involving({current.user.id}))
    if filters.program_id:
        query = query.where(ProcessingFile.program_id == filters.program_id)
    if filters.office_id:
        query = query.where(ProcessingFile.office_id == filters.office_id)
    if filters.case_manager_id:
        query = query.where(ProcessingFile.case_manager_user_id == filters.case_manager_id)
    if filters.partner_id:
        query = query.where(ProcessingFile.partner_id == filters.partner_id)
    if filters.status:
        query = query.where(ProcessingFile.status == filters.status)
    if filters.state in ("open", "overdue"):
        query = query.where(ProcessingFile.status.not_in(CLOSED))
    elif filters.state == "closed":
        query = query.where(ProcessingFile.status.in_(CLOSED))
    if filters.state == "overdue":
        query = query.where(
            ProcessingFile.stage_due_on < func.date(func.timezone("Asia/Dubai", func.now()))
        )
    if filters.opened_from:
        query = query.where(
            func.date(func.timezone("Asia/Dubai", ProcessingFile.opened_at)) >= filters.opened_from
        )
    if filters.opened_to:
        query = query.where(
            func.date(func.timezone("Asia/Dubai", ProcessingFile.opened_at)) <= filters.opened_to
        )
    if filters.search:
        term = f"%{filters.search.strip()}%"
        conditions = [
            ProcessingFile.file_number.ilike(term),
            ProcessingFile.client_name.ilike(term),
        ]
        passport = pii.passport_hash(filters.search)
        if passport and any(c.isdigit() for c in filters.search):  # a passport number: exact
            conditions.append(
                exists().where(
                    Applicant.file_id == ProcessingFile.id, Applicant.passport_hash == passport
                )
            )
        query = query.where(or_(*conditions))
    total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    files = list(
        (
            await session.scalars(
                query.order_by(ProcessingFile.opened_at.desc())
                .limit(filters.limit)
                .offset(filters.offset)
            )
        ).unique()
    )
    extras = await _extras(session, files)
    now = now_utc()
    return total, [FileListItem(**_list_item(f, extras, now)) for f in files]


async def lead_files(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID
) -> list[FileListItem]:
    """Every processing file of the lead's person (shown in the lead drawer)."""
    lead = await get_lead(session, current, lead_id)
    condition = ProcessingFile.lead_id == lead.id
    if lead.contact_id:
        condition = or_(condition, ProcessingFile.contact_id == lead.contact_id)
    files = list(
        (
            await session.scalars(
                select(ProcessingFile)
                .where(ProcessingFile.organization_id == current.organization_id, condition)
                .order_by(ProcessingFile.opened_at.desc())
            )
        ).unique()
    )
    extras = await _extras(session, files)
    now = now_utc()
    return [FileListItem(**_list_item(f, extras, now)) for f in files]


async def timeline(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID
) -> list[TimelineEntry]:
    """The file's timeline, newest first."""
    file = await get_file(session, current, file_id)
    rows = (
        await session.scalars(
            select(FileActivity)
            .where(FileActivity.file_id == file.id)
            .order_by(FileActivity.occurred_at.desc(), FileActivity.id.desc())
            .limit(500)
        )
    ).all()
    return [
        TimelineEntry(
            id=r.id,
            type=r.type,
            body=r.body,
            meta=r.meta or {},
            visibility=r.visibility,  # type: ignore[arg-type]
            user=_user(r.user),
            occurred_at=r.occurred_at,
        )
        for r in rows
    ]


# --- Options -------------------------------------------------------------------------------


async def assignable_staff(session: AsyncSession, current: CurrentUser) -> list[StaffOption]:
    """Active staff whose role (or second role) can work on processing files."""
    roles = select(RoleMenuPermission.role_id).where(
        RoleMenuPermission.menu_key == MENU, RoleMenuPermission.can_edit.is_(True)
    )
    users = (
        await session.scalars(
            select(User)
            .where(
                User.organization_id == current.organization_id,
                User.status == "active",
                User.archived_at.is_(None),
                or_(User.role_id.in_(roles), User.second_role_id.in_(roles)),
            )
            .order_by(User.full_name)
        )
    ).unique()
    return [
        StaffOption(
            id=u.id,
            full_name=u.full_name,
            username=u.username,
            role=u.role.name,
            office_id=u.staff_location_id,
        )
        for u in users
    ]


async def options(session: AsyncSession, current: CurrentUser) -> ProcessingOptions:
    """Programmes (with routes), offices and staff for opening and assigning files."""
    programs = (
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id, Program.is_active.is_(True))
            .order_by(Program.name)
        )
    ).all()
    with_stages = set(
        (
            await session.scalars(
                select(StageTemplate.program_id)
                .join(TemplateStage, TemplateStage.template_id == StageTemplate.id)
                .where(
                    StageTemplate.organization_id == current.organization_id,
                    StageTemplate.is_current.is_(True),
                )
            )
        ).all()
    )
    routes = (
        await session.scalars(
            select(ProgramRoute)
            .where(
                ProgramRoute.organization_id == current.organization_id,
                ProgramRoute.is_active.is_(True),
            )
            .order_by(ProgramRoute.sort_order, ProgramRoute.name)
        )
    ).all()
    offices = (
        await session.scalars(
            select(StaffLocation)
            .where(
                StaffLocation.organization_id == current.organization_id,
                StaffLocation.is_active.is_(True),
            )
            .order_by(StaffLocation.sort_order, StaffLocation.name)
        )
    ).all()
    return ProcessingOptions(
        programs=[
            ProgramOption(
                id=p.id,
                name=p.name,
                code=p.code,
                category=p.category,
                has_stages=p.id in with_stages,
                agent_of_record_required=p.agent_of_record_required,
                routes=[RouteOption(id=r.id, name=r.name) for r in routes if r.program_id == p.id],
            )
            for p in programs
        ],
        offices=[OfficeRef.model_validate(o) for o in offices],
        staff=await assignable_staff(session, current),
        default_office_id=current.user.staff_location_id,
    )


# --- Opening files -------------------------------------------------------------------------


async def _next_number(
    session: AsyncSession, organization_id: uuid.UUID, program: Program, opened_at: datetime
) -> str:
    code = CATEGORY_CODES.get(program.category or "other", "OTH")
    year = opened_at.astimezone(HEAD_OFFICE_TZ).year
    statement = (
        insert(FileCounter)
        .values(organization_id=organization_id, code=code, year=year, last_number=1)
        .on_conflict_do_update(
            index_elements=["organization_id", "code", "year"],
            set_={"last_number": FileCounter.last_number + 1},
        )
        .returning(FileCounter.last_number)
    )
    number = int((await session.execute(statement)).scalar_one())
    return file_number(code, year, number)


async def _program_with_stages(
    session: AsyncSession, current: CurrentUser, program_id: uuid.UUID | None
) -> tuple[Program, StageTemplate]:
    if program_id is None:
        raise invalid("program_required", "Choose the programme for this file.")
    program = await session.get(Program, program_id)
    if program is None or program.organization_id != current.organization_id:
        raise invalid("unknown_program", "That programme doesn't exist.")
    if not program.is_active:
        raise invalid("program_inactive", f"{program.name} is inactive.")
    template = await current_template(session, program.id)
    if template is None or not template.stages:
        raise invalid(
            "no_stages",
            f"{program.name} has no stage list yet. A Super Admin adds one in "
            "Settings › Processing Stages.",
        )
    return program, template


async def _route(
    session: AsyncSession, program: Program, route_id: uuid.UUID | None
) -> ProgramRoute | None:
    if route_id is None:
        return None
    route = await session.get(ProgramRoute, route_id)
    if route is None or route.program_id != program.id:
        raise invalid("unknown_route", f"That investment route isn't one of {program.name}'s.")
    return route


async def _office(
    session: AsyncSession, current: CurrentUser, office_id: uuid.UUID | None
) -> StaffLocation | None:
    if office_id is None:
        return None
    office = await session.get(StaffLocation, office_id)
    if office is None or office.organization_id != current.organization_id:
        raise invalid("unknown_office", "That office doesn't exist.")
    return office


async def _staff_ids(
    session: AsyncSession,
    current: CurrentUser,
    case_manager_id: uuid.UUID | None,
    support_ids: list[uuid.UUID],
) -> tuple[uuid.UUID | None, list[uuid.UUID]]:
    """Check that the people named can work on files."""
    allowed = {s.id for s in await assignable_staff(session, current)}
    if case_manager_id and case_manager_id not in allowed:
        raise invalid(
            "not_assignable",
            "That person can't run processing files (their role has no edit right on Processing).",
        )
    support = list(dict.fromkeys(i for i in support_ids if i != case_manager_id))
    if any(i not in allowed for i in support):
        raise invalid("not_assignable", "One of the support staff can't work on processing files.")
    return case_manager_id, support


def _activity(
    file: ProcessingFile,
    current: CurrentUser,
    type_: str,
    *,
    body: str | None = None,
    meta: dict[str, Any] | None = None,
    visibility: str = "internal",
    target: uuid.UUID | None = None,
    at: datetime | None = None,
    notified: list[uuid.UUID] | None = None,
) -> FileActivity:
    return FileActivity(
        file_id=file.id,
        user_id=current.user.id,
        type=type_,
        body=body,
        meta=meta or {},
        visibility=visibility,
        target_user_id=target,
        notified_user_ids=notified or [],
        occurred_at=at or now_utc(),
    )


async def _create(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    body: FileFields,
    *,
    client_name: str,
    contact: Contact,
    lead: Lead | None,
) -> ProcessingFile:
    from app.services import processing_money  # noqa: PLC0415 - it imports this module

    program, template = await _program_with_stages(session, current, body.program_id)
    route = await _route(session, program, body.route_id)
    if (body.case_manager_user_id or body.support_user_ids) and not _can_assign(current):
        raise forbidden("Only a Head of Processing (or above) names case managers.")
    case_manager, support = await _staff_ids(
        session, current, body.case_manager_user_id, body.support_user_ids
    )
    office_id = body.office_id
    if office_id is None:
        owner = await session.get(User, lead.owner_user_id) if lead and lead.owner_user_id else None
        office_id = (owner.staff_location_id if owner else None) or current.user.staff_location_id
    office = await _office(session, current, office_id)
    now = now_utc()
    first = template.stages[0]
    file = ProcessingFile(
        organization_id=current.organization_id,
        file_number=await _next_number(session, current.organization_id, program, now),
        program_id=program.id,
        route_id=route.id if route else None,
        stage_template_id=template.id,
        current_stage_id=first.id,
        stage_entered_at=now,
        status="active",
        office_id=office.id if office else None,
        lead_id=lead.id if lead else None,
        contact_id=contact.id,
        client_name=client_name,
        sales_owner_user_id=lead.owner_user_id if lead else None,
        case_manager_user_id=case_manager,
        partner_id=lead.partner_id if lead else None,
        agent_of_record=body.agent_of_record,
        priority=body.priority,
        opened_at=now,
        target_submission_date=body.target_submission_date,
        created_by_user_id=current.user.id,
        deal_won_at=await processing_rules.deal_won_at(session, lead.id, now) if lead else None,
    )
    session.add(file)
    await session.flush()
    entered = await processing_rules.enter_stage(session, file, first, current.user.id, now)
    for user_id in support:
        session.add(FileStaff(file_id=file.id, user_id=user_id))
    session.add(
        Applicant(
            file_id=file.id, contact_id=contact.id, full_name=client_name, relationship_="main"
        )
    )
    await processing_checklist.sync(
        session, file, current.user.id, now.astimezone(HEAD_OFFICE_TZ).date()
    )
    await processing_money.schedule_new_file(session, file, current.user.id)
    session.add(
        StageMove(
            file_id=file.id,
            to_stage_id=first.id,
            kind="opened",
            moved_by_user_id=current.user.id,
            moved_at=now,
        )
    )
    session.add(
        _activity(
            file,
            current,
            "opened",
            meta={
                "file_number": file.file_number,
                "programme": program.name,
                "stage": first.name,
                "from_lead": bool(lead),
                **_task_meta(entered),
            },
            at=now,
            notified=entered.notified,
        )
    )
    if case_manager:
        session.add(
            _activity(
                file,
                current,
                "assigned",
                meta={"role": "case_manager", "to": await _name(session, case_manager)},
                target=case_manager if case_manager != current.user.id else None,
                at=now,
            )
        )
    if lead:
        session.add(
            Activity(
                organization_id=lead.organization_id,
                lead_id=lead.id,
                user_id=current.user.id,
                type="processing_file_opened",
                occurred_at=now,
                meta={
                    "file_id": str(file.id),
                    "file_number": file.file_number,
                    "programme": program.name,
                },
            )
        )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="file_opened",
        changes={
            "file_number": file.file_number,
            "programme": program.name,
            "lead_id": str(lead.id) if lead else None,
            "client_name": client_name,
        },
        request=request,
    )
    await _follow_partner(session, current, file, first)
    return file


async def _name(session: AsyncSession, user_id: uuid.UUID | None) -> str | None:
    if user_id is None:
        return None
    user = await session.get(User, user_id)
    return user.full_name if user else None


def _task_meta(entered: processing_rules.Entered) -> dict[str, Any]:
    """Timeline meta for the task a stage rule made."""
    if entered.task is None:
        return {}
    return {"task": entered.task.title, "task_due_at": entered.task.due_at.isoformat()}


async def open_from_lead(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    lead_id: uuid.UUID,
    body: FileOpen,
) -> FileDetail:
    """Open a processing file from a won lead: client, programme, owner, partner carry over."""
    lead = await get_lead(session, current, lead_id)
    if not lead.status.is_won:
        raise invalid(
            "lead_not_won", "Open a processing file once the lead is won (status Deal Closed)."
        )
    if body.program_id is None:
        body = body.model_copy(update={"program_id": lead.program_id})
    existing = await session.scalar(
        select(ProcessingFile).where(
            ProcessingFile.lead_id == lead.id,
            ProcessingFile.program_id == body.program_id,
            ProcessingFile.status.not_in(CLOSED),
        )
    )
    if existing is not None:
        raise conflict(
            "file_exists",
            f"This client already has an open file on this programme: {existing.file_number}.",
        )
    contact = await session.get(Contact, lead.contact_id) if lead.contact_id else None
    if contact is None:
        contact = Contact(
            organization_id=lead.organization_id,
            full_name=lead.full_name,
            phone_e164=lead.phone_e164,
            email=lead.email,
            city=lead.city,
        )
        session.add(contact)
        await session.flush()
        lead.contact_id = contact.id
    file = await _create(
        session, request, current, body, client_name=lead.full_name, contact=contact, lead=lead
    )
    await session.commit()
    return await detail(session, current, file.id)


async def create_manual(
    session: AsyncSession, request: Request, current: CurrentUser, body: FileCreate
) -> FileDetail:
    """A file for a client without a won lead (Head of Processing and up)."""
    if not _can_assign(current):
        raise forbidden("Only a Head of Processing (or above) opens a file without a won lead.")
    phone = normalise_phone(body.phone) if body.phone else None
    if body.phone and (phone is None or phone.e164 is None):
        raise invalid("invalid_phone", "That phone number doesn't look right.")
    contact = Contact(
        organization_id=current.organization_id,
        full_name=body.client_name,
        phone_e164=phone.e164 if phone else None,
        email=(body.email or "").strip() or None,
    )
    session.add(contact)
    await session.flush()
    file = await _create(
        session, request, current, body, client_name=body.client_name, contact=contact, lead=None
    )
    await session.commit()
    return await detail(session, current, file.id)


# --- Working on files ----------------------------------------------------------------------


async def update(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: FileUpdate,
) -> FileDetail:
    """Change a file's details."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    fields = body.model_dump(exclude_unset=True)
    changes: dict[str, list[Any]] = {}
    if "route_id" in fields:
        route = await _route(session, file.program, fields["route_id"])
        if file.route_id != (route.id if route else None):
            changes["route"] = [
                file.route.name if file.route else None,
                route.name if route else None,
            ]
            file.route_id = route.id if route else None
    if "office_id" in fields:
        office = await _office(session, current, fields["office_id"])
        if file.office_id != (office.id if office else None):
            changes["office"] = [
                file.office.name if file.office else None,
                office.name if office else None,
            ]
            file.office_id = office.id if office else None
    if fields.get("client_name"):
        name = " ".join(str(fields["client_name"]).split())
        if name != file.client_name:
            changes["client_name"] = [file.client_name, name]
            file.client_name = name
    for key in ("priority", "target_submission_date"):
        if key in fields and fields[key] is not None and getattr(file, key) != fields[key]:
            changes[key] = [getattr(file, key), fields[key]]
            setattr(file, key, fields[key])
    if (
        "target_submission_date" in fields
        and fields["target_submission_date"] is None
        and file.target_submission_date
    ):
        changes["target_submission_date"] = [file.target_submission_date, None]
        file.target_submission_date = None
    if "agent_of_record" in fields:
        value = (fields["agent_of_record"] or "").strip() or None
        if value != file.agent_of_record:
            changes["agent_of_record"] = [file.agent_of_record, value]
            file.agent_of_record = value
    if changes:
        session.add(_activity(file, current, "edited", meta={"changes": _jsonable(changes)}))
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="processing_file",
            entity_id=file.id,
            action="file_updated",
            changes=changes,
            request=request,
        )
        await session.commit()
    return await detail(session, current, file.id)


def _jsonable(changes: dict[str, list[Any]]) -> dict[str, list[Any]]:
    return {
        k: [v.isoformat() if isinstance(v, date) else v for v in pair]
        for k, pair in changes.items()
    }


async def assign(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: AssignIn,
) -> FileDetail:
    """Name the case manager and support staff."""
    if not _can_assign(current):
        raise forbidden("Only a Head of Processing (or above) assigns files.")
    file = await get_file(session, current, file_id)
    case_manager, support = await _staff_ids(
        session, current, body.case_manager_user_id, body.support_user_ids
    )
    before_support = {s.user_id for s in file.staff}
    changes: dict[str, list[Any]] = {}
    if case_manager != file.case_manager_user_id:
        changes["case_manager"] = [
            file.case_manager.full_name if file.case_manager else None,
            await _name(session, case_manager),
        ]
        file.case_manager_user_id = case_manager
        session.add(
            _activity(
                file,
                current,
                "assigned",
                meta={"role": "case_manager", "to": changes["case_manager"][1],
                      "from": changes["case_manager"][0]},
                target=case_manager if case_manager and case_manager != current.user.id else None,
            )
        )  # fmt: skip
    if set(support) != before_support:
        for staff in list(file.staff):
            if staff.user_id not in support:
                file.staff.remove(staff)
        for user_id in support:
            if user_id not in before_support:
                file.staff.append(FileStaff(file_id=file.id, user_id=user_id))
                session.add(
                    _activity(
                        file,
                        current,
                        "assigned",
                        meta={"role": "support", "to": await _name(session, user_id)},
                        target=user_id if user_id != current.user.id else None,
                    )
                )
        removed = before_support - set(support)
        for user_id in removed:
            session.add(
                _activity(
                    file,
                    current,
                    "unassigned",
                    meta={"role": "support", "to": await _name(session, user_id)},
                )
            )
        changes["support"] = [
            sorted(str(i) for i in before_support),
            sorted(str(i) for i in support),
        ]
    if changes:
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="processing_file",
            entity_id=file.id,
            action="file_assigned",
            changes=changes,
            request=request,
        )
        await session.commit()
    return await detail(session, current, file.id)


async def _follow_partner(
    session: AsyncSession, current: CurrentUser, file: ProcessingFile, stage: TemplateStage
) -> None:
    """B2B: the partner's client follows the file's stage (forward only).

    A stage mapped to a partner milestone moves the milestone (B3). Otherwise a stage with a
    client-facing label is shared with the partner as an update (P7). Either way the partner
    gets one email, unless they switched emails off for that client.
    """
    if not (file.lead_id and file.partner_id):
        return
    lead = await session.get(Lead, file.lead_id)
    if lead is None or lead.partner_id != file.partner_id:
        return
    moved = False
    if stage.partner_milestone:
        moved = await partner_tracking_service.follow_processing_stage(
            session, lead, stage.partner_milestone, current.user.id
        )
    label = (stage.client_label or "").strip()
    if not moved and label:
        await partner_tracking_service.share_stage(
            session, lead, file.file_number, label, current.user.id
        )


async def move_stage(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: StageMoveIn,
) -> FileDetail:
    """Move the file to another stage of its list (rules in the module docstring)."""
    from app.services import processing_money  # noqa: PLC0415 - it imports this module

    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    stages = file.template.stages
    target = next((s for s in stages if s.id == body.to_stage_id), None)
    if target is None:
        raise invalid("unknown_stage", "That stage isn't in this file's stage list.")
    here = file.current_stage
    if here is not None and target.id == here.id:
        raise invalid("same_stage", f"The file is already at {here.name}.")
    here_pos = here.position if here else 0
    forward = target.position > here_pos
    problems: list[str] = []
    skipped: list[str] = []
    if forward:
        if here is not None:
            missing = [c for c in here.exit_criteria if c not in body.checked]
            if missing:
                problems.append(f"Not yet confirmed for {here.name}: " + "; ".join(missing) + ".")
        between = [s for s in stages if here_pos < s.position < target.position]
        skipped = [s.name for s in between]
        mandatory = [s.name for s in between if s.is_mandatory]
        if mandatory:
            problems.append("Skips required stage(s): " + ", ".join(mandatory) + ".")
        gates = [s.name for s in [*between, target] if s.documents_verified]
        if gates:
            docs = await processing_checklist.file_progress(session, file.id)
            if docs.done < docs.required:
                problems.append(
                    f"{gates[-1]} needs all required documents verified "
                    f"({docs.done} of {docs.required} so far)."
                )
        money = await processing_money.gate_problems(session, file, [*between, target])
    else:
        money = []
    kind = "forward" if forward else "backward"
    if problems and not _can_assign(current):
        raise invalid(
            "stage_rules",
            " ".join([*problems, *money])
            + " A Head of Processing can override this with a reason.",
        )
    if money and not processing_money.can_override_payments(current):
        raise invalid(
            "payment_gate",
            " ".join([*problems, *money]) + " Finance can override this with a reason.",
        )
    problems += money
    if problems:
        if not body.override_reason:
            raise invalid(
                "override_reason_required", " ".join(problems) + " Give a reason to override."
            )
        kind = "override"
    now = now_utc()
    days = _days_since(file.stage_entered_at, now)
    session.add(
        StageMove(
            file_id=file.id,
            from_stage_id=here.id if here else None,
            to_stage_id=target.id,
            kind=kind,
            moved_by_user_id=current.user.id,
            moved_at=now,
            days_in_previous=days,
            comment=body.comment,
            override_reason=body.override_reason if kind == "override" else None,
            checked=[c for c in body.checked if here and c in here.exit_criteria],
        )
    )
    file.current_stage_id = target.id
    file.stage_entered_at = now
    entered = await processing_rules.enter_stage(session, file, target, current.user.id, now)
    session.add(
        _activity(
            file,
            current,
            "stage_moved",
            body=body.comment,
            meta={
                "from": here.name if here else None,
                "to": target.name,
                "kind": kind,
                "days_in_previous": days,
                "override_reason": body.override_reason if kind == "override" else None,
                "skipped": skipped,
                **_task_meta(entered),
            },
            at=now,
            notified=entered.notified,
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="stage_overridden" if kind == "override" else "stage_moved",
        changes={
            "stage": [here.name if here else None, target.name],
            **({"override_reason": body.override_reason} if kind == "override" else {}),
        },
        request=request,
    )
    if forward:
        await _follow_partner(session, current, file, target)
    await session.commit()
    return await detail(session, current, file.id)


async def set_status(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: StatusIn,
) -> FileDetail:
    """Change the file's status (closing and reopening: Head of Processing and up)."""
    from app.services import processing_kyc  # noqa: PLC0415 - it imports this module

    if not (_can_edit(current) or _can_hold(current)):
        raise forbidden("You can view this file but not change it.")
    file = await get_file(session, current, file_id)
    before = file.status
    not_archived(file)
    if body.status == before:
        raise invalid("same_status", f"The file is already {STATUS_LABEL[before].lower()}.")
    if body.status not in TRANSITIONS.get(before, ()):
        options = ", ".join(STATUS_LABEL[s] for s in TRANSITIONS.get(before, ()))
        raise invalid(
            "status_not_allowed", f"From {STATUS_LABEL[before]} the file can go to: {options}."
        )
    if body.status not in allowed_statuses(current, file):
        if "on_hold_compliance" in (body.status, before):
            raise forbidden("Only Compliance puts a file on compliance hold or releases it.")
        if not _can_edit(current):
            raise forbidden("You can view this file but not change it.")
        raise forbidden("Only a Head of Processing (or above) closes or reopens a file.")
    if body.status == "submitted":
        blockers = await processing_kyc.gate(session, file)
        if blockers:
            raise invalid("kyc_gate", "KYC isn't approved yet. " + "; ".join(blockers) + ".")
    reopening = before in CLOSED
    if (body.status in NEEDS_REASON or reopening) and not body.reason:
        raise invalid("reason_required", "Give a reason.")
    now = now_utc()
    file.status = body.status
    if body.status == "on_hold_client":
        processing_sla.pause(file, now)  # the stage clock stops while the client holds it
    elif before == "on_hold_client":
        processing_sla.resume(file, now)
    if body.status in CLOSED:
        file.closed_at, file.close_reason = now, body.reason
    elif reopening:
        file.closed_at, file.close_reason = None, None
    session.add(
        _activity(
            file,
            current,
            "status_changed",
            body=body.reason,
            meta={"from": before, "to": body.status},
            at=now,
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="file_reopened"
        if reopening
        else "file_closed"
        if body.status in CLOSED
        else "status_changed",
        changes={
            "status": [before, body.status],
            **({"reason": body.reason} if body.reason else {}),
        },
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


# --- Applicants and references -------------------------------------------------------------


async def add_applicant(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: ApplicantIn,
) -> FileDetail:
    """Add an applicant (one main applicant per file)."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    if body.relationship == "main":
        raise invalid("main_exists", "The file already has its main applicant.")
    count = int(await session.scalar(select(func.count()).where(Applicant.file_id == file.id)) or 0)
    if count >= 30:
        raise invalid("too_many_applicants", "A file can have up to 30 applicants.")
    applicant = Applicant(
        file_id=file.id,
        full_name=" ".join(body.full_name.split()),
        relationship_=body.relationship,
        date_of_birth=body.date_of_birth,
        nationality=body.nationality,
        passport_number=body.passport_number,
        passport_hash=pii.passport_hash(body.passport_number),
        passport_expiry=body.passport_expiry,
        is_included=body.is_included,
        sort_order=count,
    )
    session.add(applicant)
    session.add(
        _activity(
            file,
            current,
            "applicant_added",
            meta={"name": applicant.full_name, "relationship": body.relationship},
        )
    )
    await session.flush()
    await processing_checklist.sync(session, file, current.user.id, _today())
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="applicant_added",
        changes={"applicant": applicant.full_name, "relationship": body.relationship},
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


async def _applicant(
    session: AsyncSession, current: CurrentUser, applicant_id: uuid.UUID
) -> tuple[Applicant, ProcessingFile]:
    applicant = await session.get(Applicant, applicant_id)
    if applicant is None:
        raise not_found("Applicant")
    file = await get_file(session, current, applicant.file_id)
    return applicant, file


async def update_applicant(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    applicant_id: uuid.UUID,
    body: ApplicantUpdate,
) -> FileDetail:
    """Change an applicant's details."""
    _require_edit(current)
    applicant, file = await _applicant(session, current, applicant_id)
    _open_file(file)
    fields = body.model_dump(exclude_unset=True)
    if "relationship" in fields:
        new = fields.pop("relationship")
        if new is not None and (new == "main") != (applicant.relationship_ == "main"):
            raise invalid("main_fixed", "The main applicant stays the main applicant.")
        if new is not None:
            fields["relationship_"] = new
    if fields.get("full_name"):
        fields["full_name"] = " ".join(fields["full_name"].split())
    elif "full_name" in fields:
        fields.pop("full_name")
    if "is_included" in fields and fields["is_included"] is None:
        fields.pop("is_included")
    changes: dict[str, list[Any]] = {}
    for key, value in fields.items():
        if getattr(applicant, key) != value:
            masked = key in SENSITIVE  # encrypted at rest: never copied into the audit log
            changes[key.rstrip("_")] = (
                ["(hidden)", "(changed)"] if masked else [getattr(applicant, key), value]
            )
            setattr(applicant, key, value)
    if "passport_number" in changes:
        applicant.passport_hash = pii.passport_hash(applicant.passport_number)
    if changes:
        session.add(
            _activity(
                file,
                current,
                "applicant_updated",
                meta={"name": applicant.full_name, "fields": sorted(changes)},
            )
        )
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="processing_file",
            entity_id=file.id,
            action="applicant_updated",
            changes={"applicant": applicant.full_name, **_jsonable(changes)},
            request=request,
        )
        await processing_checklist.sync(session, file, current.user.id, _today())
        await session.commit()
    return await detail(session, current, file.id)


async def remove_applicant(
    session: AsyncSession, request: Request, current: CurrentUser, applicant_id: uuid.UUID
) -> FileDetail:
    """Remove a dependant added by mistake (the main applicant stays)."""
    _require_edit(current)
    applicant, file = await _applicant(session, current, applicant_id)
    _open_file(file)
    if applicant.relationship_ == "main":
        raise invalid("main_fixed", "The main applicant can't be removed.")
    uploaded = await session.scalar(
        select(func.count())
        .select_from(DocumentVersion)
        .join(FileDocument, FileDocument.id == DocumentVersion.document_id)
        .where(FileDocument.applicant_id == applicant.id, DocumentVersion.status == "active")
    )
    if uploaded:
        raise invalid(
            "applicant_has_documents",
            f"{applicant.full_name} has uploaded documents. Untick Included instead.",
        )
    await session.delete(applicant)
    session.add(_activity(file, current, "applicant_removed", meta={"name": applicant.full_name}))
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="applicant_removed",
        changes={"applicant": applicant.full_name},
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


async def add_reference(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: ReferenceIn,
) -> FileDetail:
    """Record a government number on the file."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    reference = AuthorityReference(
        file_id=file.id,
        kind=body.kind,
        value=body.value,
        issued_on=body.issued_on,
        notes=body.notes,
        created_by_user_id=current.user.id,
        created_at=now_utc(),
    )
    session.add(reference)
    session.add(
        _activity(file, current, "reference_added", meta={"kind": body.kind, "value": body.value})
    )
    await session.flush()
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="reference_added",
        changes={"kind": body.kind, "value": body.value},
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


async def remove_reference(
    session: AsyncSession, request: Request, current: CurrentUser, reference_id: uuid.UUID
) -> FileDetail:
    """Remove a government number entered by mistake."""
    _require_edit(current)
    reference = await session.get(AuthorityReference, reference_id)
    if reference is None:
        raise not_found("Reference")
    file = await get_file(session, current, reference.file_id)
    _open_file(file)
    await session.delete(reference)
    session.add(
        _activity(
            file,
            current,
            "reference_removed",
            meta={"kind": reference.kind, "value": reference.value},
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="reference_removed",
        changes={"kind": reference.kind, "value": reference.value},
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


# --- Authority queries (RFEs) --------------------------------------------------------------


async def _queries(session: AsyncSession, file_id: uuid.UUID, today: date) -> list[QueryOut]:
    rows = (
        await session.scalars(
            select(AuthorityQuery)
            .where(AuthorityQuery.file_id == file_id, AuthorityQuery.deleted_at.is_(None))
            .order_by(AuthorityQuery.received_on.desc(), AuthorityQuery.created_at.desc())
        )
    ).all()
    return [
        QueryOut(
            id=q.id,
            received_on=q.received_on,
            description=q.description,
            response_due_on=q.response_due_on,
            responded_on=q.responded_on,
            outcome=q.outcome,
            days_left=(q.response_due_on - today).days
            if q.response_due_on and q.responded_on is None
            else None,
            created_at=q.created_at,
        )
        for q in rows
    ]


def _query_meta(query: AuthorityQuery) -> dict[str, Any]:
    return {
        "description": query.description[:200],
        "due": query.response_due_on.isoformat() if query.response_due_on else None,
    }


async def add_query(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID, body: QueryIn
) -> FileDetail:
    """Log a query (RFE) from the authority; the case manager is alerted straight away."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    if body.response_due_on and body.response_due_on < body.received_on:
        raise invalid("query_due_before_received", "The deadline is before the date received.")
    query = AuthorityQuery(
        file_id=file.id,
        received_on=body.received_on,
        description=body.description,
        response_due_on=body.response_due_on,
        created_by_user_id=current.user.id,
    )
    session.add(query)
    await session.flush()
    session.add(_activity(file, current, "rfe_logged", meta=_query_meta(query)))
    _audit_query(session, request, current, file, "rfe_logged", _query_meta(query))
    await processing_alerts.refresh_file(session, file)
    await session.commit()
    return await detail(session, current, file.id)


async def update_query(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    query_id: uuid.UUID,
    body: QueryUpdate,
) -> FileDetail:
    """Change a query or record its answer (answering clears its alerts)."""
    _require_edit(current)
    query = await session.get(AuthorityQuery, query_id)
    if query is None or query.deleted_at is not None:
        raise not_found("Query")
    file = await get_file(session, current, query.file_id)
    _open_file(file)
    given = body.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    for key, value in given.items():
        if key in ("received_on", "description") and value is None:
            continue
        before = getattr(query, key)
        if before != value:
            changes[key] = [str(before) if before else None, str(value) if value else None]
            setattr(query, key, value)
    if query.response_due_on and query.response_due_on < query.received_on:
        raise invalid("query_due_before_received", "The deadline is before the date received.")
    if query.responded_on and query.responded_on < query.received_on:
        raise invalid("query_answered_before_received", "The answer is dated before the query.")
    if not changes:
        return await detail(session, current, file.id)
    answered = "responded_on" in changes and query.responded_on is not None
    meta = {**_query_meta(query), "outcome": query.outcome} if answered else _query_meta(query)
    action = "rfe_answered" if answered else "rfe_updated"
    session.add(_activity(file, current, action, meta=meta))
    _audit_query(session, request, current, file, action, changes)
    await session.flush()
    await processing_alerts.refresh_file(session, file)
    await session.commit()
    return await detail(session, current, file.id)


async def remove_query(
    session: AsyncSession, request: Request, current: CurrentUser, query_id: uuid.UUID
) -> FileDetail:
    """Remove a query logged by mistake (kept, hidden)."""
    _require_edit(current)
    query = await session.get(AuthorityQuery, query_id)
    if query is None or query.deleted_at is not None:
        raise not_found("Query")
    file = await get_file(session, current, query.file_id)
    _open_file(file)
    query.deleted_at = now_utc()
    session.add(_activity(file, current, "rfe_removed", meta=_query_meta(query)))
    _audit_query(session, request, current, file, "rfe_removed", _query_meta(query))
    await session.flush()
    await processing_alerts.refresh_file(session, file)
    await session.commit()
    return await detail(session, current, file.id)


def _audit_query(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file: ProcessingFile,
    action: str,
    changes: dict[str, Any],
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action=action,
        changes=changes,
        request=request,
    )


MENTION = re.compile(r"(?<![\w.@])@([A-Za-z0-9._-]{3,50})")


async def mentioned_users(session: AsyncSession, current: CurrentUser, text: str) -> list[User]:
    """Active colleagues named as ``@username`` in a note (never the writer)."""
    names = {m.rstrip(".").lower() for m in MENTION.findall(text)}
    if not names:
        return []
    return list(
        (
            await session.scalars(
                select(User).where(
                    User.organization_id == current.organization_id,
                    func.lower(User.username).in_(names),
                    User.status == "active",
                    User.id != current.user.id,
                )
            )
        ).all()
    )


async def add_note(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID, body: NoteIn
) -> TimelineEntry:
    """A note on the file timeline (anyone who can see the file); ``@username`` rings their bell."""
    file = await get_file(session, current, file_id)
    mentioned = await mentioned_users(session, current, body.body)
    meta = (
        {"by": current.user.full_name, "mentions": [u.full_name for u in mentioned]}
        if mentioned
        else {}
    )
    entry = _activity(
        file,
        current,
        "note",
        body=body.body,
        visibility=body.visibility,
        meta=meta,
        notified=[u.id for u in mentioned],
    )
    session.add(entry)
    await session.commit()
    return TimelineEntry(
        id=entry.id,
        type=entry.type,
        body=entry.body,
        meta=meta,
        visibility=entry.visibility,  # type: ignore[arg-type]
        user=UserRef.model_validate(current.user),
        occurred_at=entry.occurred_at,
    )


# --- File tasks (P2) -----------------------------------------------------------------------


def _task_out(task: Task, now: datetime) -> FileTaskOut:
    return FileTaskOut(
        id=task.id,
        title=task.title or "Task",
        due_at=task.due_at,
        completed_at=task.completed_at,
        is_overdue=task.completed_at is None and task.due_at < now,
        created_from=task.created_from,  # type: ignore[arg-type]
        assignee=_user(task.assignee),
    )


async def _file_tasks(
    session: AsyncSession, file_id: uuid.UUID, now: datetime
) -> list[FileTaskOut]:
    """Open tasks (soonest first), then the 20 most recently completed."""
    tasks = (
        await session.scalars(
            select(Task)
            .where(Task.file_id == file_id)
            .order_by(Task.completed_at.is_not(None), Task.due_at)
            .execution_options(populate_existing=True)
        )
    ).unique()
    open_, done = [], []
    for task in tasks:
        (done if task.completed_at else open_).append(task)
    done.sort(key=lambda t: t.completed_at or now, reverse=True)
    return [_task_out(t, now) for t in [*open_, *done[:20]]]


async def add_file_task(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: FileTaskIn,
) -> FileDetail:
    """A task on the file, for the person named (the case manager or you by default)."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    _open_file(file)
    assignee = body.assigned_to_user_id or file.case_manager_user_id or current.user.id
    if assignee != current.user.id:
        allowed = {s.id for s in await assignable_staff(session, current)}
        if assignee not in allowed:
            raise invalid("not_assignable", "That person can't work on processing files.")
    now = now_utc()
    if body.due_on < processing_rules.local_date(now):
        raise invalid("due_in_past", "Choose today or a later day.")
    task = Task(
        organization_id=file.organization_id,
        file_id=file.id,
        assigned_to_user_id=assignee,
        type="processing",
        title=body.title,
        due_at=processing_rules.due_at(body.due_on),
        created_from="manual",
        created_by_user_id=current.user.id,
    )
    session.add(task)
    session.add(
        _activity(
            file,
            current,
            "task_created",
            meta={"task": body.title, "due_on": body.due_on.isoformat(),
                  "to": await _name(session, assignee)},
            at=now,
            notified=[assignee] if assignee != current.user.id else [],
        )
    )  # fmt: skip
    await session.commit()
    return await detail(session, current, file.id)


async def update_file_task(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    task_id: uuid.UUID,
    body: FileTaskUpdate,
) -> FileTaskOut:
    """Complete, reopen or move a file task (its assignee, or anyone who can work on the file)."""
    task = await session.scalar(
        select(Task)
        .where(Task.id == task_id, Task.organization_id == current.organization_id)
        .execution_options(populate_existing=True)
    )
    if task is None or task.file_id is None:
        raise not_found("Task")
    file = await get_file(session, current, task.file_id)
    if task.assigned_to_user_id != current.user.id:
        _require_edit(current)
    now = now_utc()
    changed = False
    if body.completed is not None:
        if body.completed and task.completed_at is None:
            task.completed_at, task.completed_by_user_id = now, current.user.id
            session.add(
                _activity(file, current, "task_completed", meta={"task": task.title}, at=now)
            )
            changed = True
        elif not body.completed and task.completed_at is not None:
            task.completed_at, task.completed_by_user_id = None, None
            session.add(
                _activity(file, current, "task_reopened", meta={"task": task.title}, at=now)
            )
            changed = True
    if body.due_on is not None and processing_rules.due_at(body.due_on) != task.due_at:
        if body.due_on < processing_rules.local_date(now):
            raise invalid("due_in_past", "Choose today or a later day.")
        task.due_at = processing_rules.due_at(body.due_on)
        changed = True
    if changed:
        await session.commit()
        await session.refresh(task)
    return _task_out(task, now)
