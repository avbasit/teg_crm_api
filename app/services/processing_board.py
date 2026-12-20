"""Processing P2: the pipeline board (one programme's open files, by stage).

Columns are the programme's current stage list. A file opened on an older version of the
list sits in the column with the same stage name, or in "Older stage list" when its stage
no longer exists. Cards move within their own version's stages, through the same
``move_stage`` rules as File 360 (exit criteria, skipped required stages, override).
"""

import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.configuration import Program
from app.models.leads import Task
from app.models.organization import Organization
from app.models.processing import ProcessingFile, StageTemplate, TemplateStage
from app.schemas.processing import (
    BoardCard,
    BoardColumn,
    BoardOut,
    BoardProgram,
    BoardStage,
    Handover,
    ProgramRef,
    StageClock,
)
from app.schemas.users import UserRef
from app.services import processing_rules, processing_sla
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_service import CLOSED, MENU, _involving, _scoped
from app.services.stage_template_service import current_template

OTHER = "__other"
MAX_CARDS = 500


def _key(name: str) -> str:
    return " ".join(name.casefold().split())


async def _programs(session: AsyncSession, current: CurrentUser) -> list[BoardProgram]:
    """Programmes with a stage list, busiest first (open files in the caller's scope)."""
    counts_query = await _scoped(
        session,
        current,
        select(ProcessingFile.program_id, func.count())
        .where(ProcessingFile.status.not_in(CLOSED))
        .group_by(ProcessingFile.program_id),
    )
    counts = dict((await session.execute(counts_query)).all())
    programs = (
        await session.scalars(
            select(Program)
            .where(
                Program.organization_id == current.organization_id,
                Program.id.in_(
                    select(StageTemplate.program_id)
                    .join(TemplateStage, TemplateStage.template_id == StageTemplate.id)
                    .where(StageTemplate.is_current.is_(True))
                ),
            )
            .order_by(Program.name)
        )
    ).all()
    rows = [
        BoardProgram(id=p.id, name=p.name, code=p.code, open_files=int(counts.get(p.id, 0)))
        for p in programs
        if p.is_active or counts.get(p.id)
    ]
    return sorted(rows, key=lambda r: (-r.open_files, r.name))


async def board(
    session: AsyncSession,
    current: CurrentUser,
    program_id: uuid.UUID | None,
    *,
    mine: bool = False,
    case_manager_id: uuid.UUID | None = None,
    office_id: uuid.UUID | None = None,
) -> BoardOut:
    """The board for one programme (the busiest one when none is given)."""
    programs = await _programs(session, current)
    can_move = current.can(MENU, "edit")
    can_override = current.can(MENU, "assign")
    empty = Handover(files=0, average_days=None, longest_days=None)
    chosen = next((p for p in programs if p.id == program_id), None) if program_id else None
    if chosen is None and program_id is None and programs:
        chosen = programs[0]
    if chosen is None:
        return BoardOut(
            programs=programs, program=None, columns=[], stages={}, cards=[], handover=empty,
            can_move=can_move, can_override=can_override,
        )  # fmt: skip
    program = await session.get(Program, chosen.id)
    assert program is not None
    template = await current_template(session, program.id)
    stages = list(template.stages) if template else []

    query = await _scoped(
        session,
        current,
        select(ProcessingFile).where(
            ProcessingFile.program_id == program.id, ProcessingFile.status.not_in(CLOSED)
        ),
    )
    if mine:
        query = query.where(_involving({current.user.id}))
    if case_manager_id:
        query = query.where(ProcessingFile.case_manager_user_id == case_manager_id)
    if office_id:
        query = query.where(ProcessingFile.office_id == office_id)
    files = list(
        (
            await session.scalars(query.order_by(ProcessingFile.stage_entered_at).limit(MAX_CARDS))
        ).unique()
    )
    open_tasks = (
        dict(
            (
                await session.execute(
                    select(Task.file_id, func.count())
                    .where(Task.file_id.in_([f.id for f in files]), Task.completed_at.is_(None))
                    .group_by(Task.file_id)
                )
            ).all()
        )
        if files
        else {}
    )

    now = now_utc()
    today = processing_rules.local_date(now)
    org = await session.get(Organization, current.organization_id)
    rules = processing_sla.rules_of(org.settings if org else None)
    column_keys = {_key(s.name) for s in stages}
    versions: dict[str, list[BoardStage]] = {}
    cards: list[BoardCard] = []
    for file in files:
        tid = str(file.stage_template_id)
        if tid not in versions:
            versions[tid] = [
                BoardStage(
                    id=s.id,
                    name=s.name,
                    position=s.position,
                    is_mandatory=s.is_mandatory,
                    exit_criteria=list(s.exit_criteria),
                    documents_verified=s.documents_verified,
                )
                for s in file.template.stages
            ]
        stage_key = _key(file.current_stage.name) if file.current_stage else ""
        overdue = (
            file.stage_due_on is not None and file.paused_at is None and today > file.stage_due_on
        )
        cards.append(
            BoardCard(
                id=file.id,
                file_number=file.file_number,
                client_name=file.client_name,
                status=file.status,  # type: ignore[arg-type]
                priority=file.priority,  # type: ignore[arg-type]
                column=stage_key if stage_key in column_keys else OTHER,
                template_id=file.stage_template_id,
                current_stage_id=file.current_stage_id,
                days_in_stage=max(0, (now - file.stage_entered_at).days),
                stage_due_on=file.stage_due_on,
                overdue=overdue,
                clock=StageClock(**vars(processing_sla.clock(file, now, rules))),
                case_manager=UserRef.model_validate(file.case_manager)
                if file.case_manager
                else None,
                open_tasks=int(open_tasks.get(file.id, 0)),
            )
        )
    if template is not None:
        versions.setdefault(
            str(template.id),
            [
                BoardStage(
                    id=s.id,
                    name=s.name,
                    position=s.position,
                    is_mandatory=s.is_mandatory,
                    exit_criteria=list(s.exit_criteria),
                    documents_verified=s.documents_verified,
                )
                for s in stages
            ],
        )

    columns = [
        BoardColumn(
            key=_key(s.name),
            name=s.name,
            position=s.position,
            expected_days=s.expected_days,
            is_mandatory=s.is_mandatory,
            count=sum(1 for c in cards if c.column == _key(s.name)),
            overdue=sum(1 for c in cards if c.column == _key(s.name) and c.overdue),
        )
        for s in stages
    ]
    others = [c for c in cards if c.column == OTHER]
    if others:
        columns.append(
            BoardColumn(
                key=OTHER,
                name="Older stage list",
                position=len(stages) + 1,
                expected_days=None,
                is_mandatory=False,
                count=len(others),
                overdue=sum(1 for c in others if c.overdue),
            )
        )

    return BoardOut(
        programs=programs,
        program=ProgramRef(
            id=program.id, name=program.name, code=program.code, category=program.category
        ),
        columns=columns,
        stages=versions,
        cards=cards,
        handover=await _handover(session, current, program.id),
        can_move=can_move,
        can_override=can_override,
    )


async def _handover(session: AsyncSession, current: CurrentUser, program_id: uuid.UUID) -> Handover:
    """Deal won → file opened for the programme's files opened in the last 12 months."""
    days = func.extract("epoch", ProcessingFile.opened_at - ProcessingFile.deal_won_at) / 86400
    query = await _scoped(
        session,
        current,
        select(func.count(), func.avg(days), func.max(days)).where(
            ProcessingFile.program_id == program_id,
            ProcessingFile.deal_won_at.is_not(None),
            ProcessingFile.opened_at >= now_utc() - timedelta(days=365),
        ),
    )
    count, average, longest = (await session.execute(query)).one()
    return Handover(
        files=int(count or 0),
        average_days=round(float(average), 1) if average is not None else None,
        longest_days=int(longest) if longest is not None else None,
    )
