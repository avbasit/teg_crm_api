"""Settings › Processing Stages: each programme's own stage list (decision 18 Dec 2026).

A Super Admin edits a programme's stages by hand (the ``settings.processing_stages``
edit right). The list is versioned (PR-D2): while no file uses the current version it is
changed in place; once a file uses it, saving makes a new version and running files keep
the one they were opened with. A programme with no stage list cannot open files.

Stage rules (P2: task, due days, notify; P3: documents verified; P4: expected time) are
behaviour, not structure: when only rules change they are updated in place, so running
files follow the new rules too (a re-timed stage gives its running files a new due date).
"""

import uuid

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import not_found
from app.models.configuration import Program
from app.models.processing import ProcessingFile, StageTemplate, TemplateStage
from app.repositories.audit_repository import add_audit_log
from app.schemas.processing import (
    ProgramRef,
    StageListOut,
    StageListSave,
    StageListSummary,
    StageOut,
)
from app.services import processing_sla
from app.services.access import CurrentUser

CLOSED = ("completed", "withdrawn", "refused", "cancelled")


async def current_template(session: AsyncSession, program_id: uuid.UUID) -> StageTemplate | None:
    """The programme's current stage list, if it has one."""
    return await session.scalar(
        select(StageTemplate)
        .where(StageTemplate.program_id == program_id, StageTemplate.is_current.is_(True))
        .execution_options(populate_existing=True)
    )


async def _program(session: AsyncSession, current: CurrentUser, program_id: uuid.UUID) -> Program:
    program = await session.get(Program, program_id)
    if program is None or program.organization_id != current.organization_id:
        raise not_found("Programme")
    return program


def _ref(program: Program) -> ProgramRef:
    return ProgramRef(
        id=program.id, name=program.name, code=program.code, category=program.category
    )


async def summaries(session: AsyncSession, current: CurrentUser) -> list[StageListSummary]:
    """Every programme with its current stage list's size and open files."""
    programs = (
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id)
            .order_by(Program.is_active.desc(), Program.name)
        )
    ).all()
    templates = {
        t.program_id: t
        for t in (
            await session.scalars(
                select(StageTemplate).where(
                    StageTemplate.organization_id == current.organization_id,
                    StageTemplate.is_current.is_(True),
                )
            )
        ).all()
    }
    open_files = dict(
        (
            await session.execute(
                select(ProcessingFile.program_id, func.count())
                .where(
                    ProcessingFile.organization_id == current.organization_id,
                    ProcessingFile.status.not_in(CLOSED),
                )
                .group_by(ProcessingFile.program_id)
            )
        ).all()
    )
    return [
        StageListSummary(
            program=_ref(p),
            is_active=p.is_active,
            version=templates[p.id].version if p.id in templates else None,
            stage_count=len(templates[p.id].stages) if p.id in templates else 0,
            open_files=int(open_files.get(p.id, 0)),
        )
        for p in programs
    ]


async def _files_on(session: AsyncSession, template_id: uuid.UUID) -> int:
    return int(
        await session.scalar(
            select(func.count()).where(ProcessingFile.stage_template_id == template_id)
        )
        or 0
    )


async def stage_list(
    session: AsyncSession, current: CurrentUser, program_id: uuid.UUID
) -> StageListOut:
    """A programme's current stage list (empty when it has none yet)."""
    program = await _program(session, current, program_id)
    template = await current_template(session, program.id)
    if template is None:
        return StageListOut(
            program=_ref(program), template_id=None, version=None, stages=[], files_on_version=0
        )
    return StageListOut(
        program=_ref(program),
        template_id=template.id,
        version=template.version,
        stages=[StageOut.model_validate(s) for s in template.stages],
        files_on_version=await _files_on(session, template.id),
    )


RULE_FIELDS = (
    "expected_days",
    "expected_unit",
    "task_title",
    "task_due_days",
    "notify",
    "documents_verified",
)


def _snapshot(template: StageTemplate | None) -> list[dict[str, object]]:
    if template is None:
        return []
    return [
        {
            "name": s.name,
            "expected_days": s.expected_days,
            "expected_unit": s.expected_unit,
            "is_mandatory": s.is_mandatory,
            "client_label": s.client_label,
            "exit_criteria": list(s.exit_criteria),
            "partner_milestone": s.partner_milestone,
            "task_title": s.task_title,
            "task_due_days": s.task_due_days,
            "notify": list(s.notify or []),
            "documents_verified": s.documents_verified,
        }
        for s in template.stages
    ]


def _structure(snapshot: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{k: v for k, v in stage.items() if k not in RULE_FIELDS} for stage in snapshot]


async def save(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    program_id: uuid.UUID,
    body: StageListSave,
) -> StageListOut:
    """Replace the programme's stages (a new version when files already use the current one)."""
    program = await _program(session, current, program_id)
    template = await current_template(session, program.id)
    before = _snapshot(template)
    after = [stage.model_dump() for stage in body.stages]
    if before == after:
        return await stage_list(session, current, program.id)
    if template is not None and _structure(before) == _structure(after):
        retimed: list[TemplateStage] = []
        for stage, new in zip(template.stages, body.stages, strict=True):
            if stage.expected_days != new.expected_days:
                retimed.append(stage)
            stage.expected_days, stage.expected_unit = new.expected_days, new.expected_unit
            stage.task_title, stage.task_due_days = new.task_title, new.task_due_days
            stage.notify = list(new.notify)
            stage.documents_verified = new.documents_verified
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="stage_template",
            entity_id=template.id,
            action="stage_rules_saved",
            changes={
                "programme": program.name,
                "version": template.version,
                "rules": [
                    [{k: b[k] for k in RULE_FIELDS} for b in before],
                    [{k: a[k] for k in RULE_FIELDS} for a in after],
                ],
            },
            request=request,
        )
        if retimed:  # running files in a re-timed stage get a new due date
            files = (
                await session.scalars(
                    select(ProcessingFile).where(
                        ProcessingFile.current_stage_id.in_([s.id for s in retimed]),
                        ProcessingFile.status.not_in(CLOSED),
                    )
                )
            ).all()
            for file in files:
                stage = next(s for s in retimed if s.id == file.current_stage_id)
                file.stage_due_on = processing_sla.stage_due(file, stage.expected_days)
        await session.commit()
        return await stage_list(session, current, program.id)
    if template is not None and await _files_on(session, template.id) == 0:
        template.stages.clear()
        await session.flush()
        target = template
    else:
        version = (template.version + 1) if template else 1
        if template is not None:
            template.is_current = False
            await session.flush()
        target = StageTemplate(
            organization_id=current.organization_id,
            program_id=program.id,
            version=version,
            is_current=True,
            created_by_user_id=current.user.id,
        )
        session.add(target)
        await session.flush()
    for position, stage in enumerate(body.stages, start=1):
        session.add(TemplateStage(template_id=target.id, position=position, **stage.model_dump()))
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="stage_template",
        entity_id=target.id,
        action="stage_list_saved",
        changes={
            "programme": program.name,
            "version": target.version,
            "stages": [[s["name"] for s in before], [s["name"] for s in after]],
        },
        request=request,
    )
    await session.commit()
    return await stage_list(session, current, program.id)
