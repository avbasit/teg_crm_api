"""`/audit-logs`: who changed what (Settings › Audit Log). Rights: `settings.audit_log`.

Read-only (PR-C6): filter by area, action, person, processing file (its number) and period
(Dubai days). Entries include the IP address, document views and downloads.
"""

import uuid
from datetime import date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.core.database import DbSession
from app.core.errors import invalid
from app.dependencies import CurrentUserDep, RequirePermission
from app.models.identity import User
from app.models.processing import ProcessingFile
from app.repositories.audit_repository import list_audit_logs
from app.schemas.common import ErrorResponse, Page
from app.schemas.settings import AuditLogOut
from app.schemas.users import UserRef
from app.services.processing_service import HEAD_OFFICE_TZ

router = APIRouter(prefix="/audit-logs", tags=["audit"], responses={403: {"model": ErrorResponse}})
VIEW = RequirePermission("settings.audit_log", "view")


class AuditPerson(BaseModel):
    """Someone who can appear in the log (for the person filter)."""

    id: uuid.UUID
    full_name: str
    active: bool


def _file_id(entity_type: str, entity_id: str) -> uuid.UUID | None:
    if entity_type != "processing_file":
        return None
    try:
        return uuid.UUID(entity_id)
    except ValueError:
        return None


@router.get("/people", response_model=list[AuditPerson], dependencies=[VIEW])
async def people(current: CurrentUserDep, session: DbSession) -> list[AuditPerson]:
    """Everyone in the organisation, archived people too, by name."""
    rows = await session.scalars(
        select(User).where(User.organization_id == current.organization_id).order_by(User.full_name)
    )
    return [
        AuditPerson(id=u.id, full_name=u.full_name, active=u.archived_at is None)
        for u in rows.unique()
    ]


@router.get("", response_model=Page[AuditLogOut], dependencies=[VIEW])
async def get_audit_logs(  # noqa: PLR0913 - one parameter per filter
    current: CurrentUserDep,
    session: DbSession,
    entity_type: Annotated[str | None, Query(max_length=40)] = None,
    entity_id: Annotated[str | None, Query(max_length=64)] = None,
    actor_user_id: uuid.UUID | None = None,
    action: Annotated[str | None, Query(max_length=60)] = None,
    file_number: Annotated[str | None, Query(max_length=40)] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AuditLogOut]:
    """Newest first, filtered by record, action, person, processing file and period."""
    if file_number:
        file_id = await session.scalar(
            select(ProcessingFile.id).where(
                ProcessingFile.organization_id == current.organization_id,
                ProcessingFile.file_number.ilike(file_number.strip()),
            )
        )
        if file_id is None:
            return Page(items=[], total=0, limit=limit, offset=offset)
        entity_type, entity_id = "processing_file", str(file_id)
    if date_from and date_to and date_from > date_to:
        raise invalid("invalid_period", "The start of the period is after its end.")
    since = datetime.combine(date_from, time.min, HEAD_OFFICE_TZ) if date_from else None
    until = (
        datetime.combine(date_to + timedelta(days=1), time.min, HEAD_OFFICE_TZ) if date_to else None
    )
    logs, total = await list_audit_logs(
        session,
        organization_id=current.organization_id,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_user_id=actor_user_id,
        limit=limit,
        offset=offset,
        action=action,
        since=since,
        until=until,
    )
    actor_ids = {log.actor_user_id for log in logs if log.actor_user_id}
    actors = (
        {
            user.id: UserRef.model_validate(user)
            for user in (await session.scalars(select(User).where(User.id.in_(actor_ids)))).unique()
        }
        if actor_ids
        else {}
    )
    file_ids = {i for log in logs if (i := _file_id(log.entity_type, log.entity_id))}
    numbers: dict[uuid.UUID, str] = (
        {
            i: n
            for i, n in (
                await session.execute(
                    select(ProcessingFile.id, ProcessingFile.file_number).where(
                        ProcessingFile.id.in_(file_ids)
                    )
                )
            ).all()
        }
        if file_ids
        else {}
    )
    items = [
        AuditLogOut(
            id=log.id,
            actor=actors.get(log.actor_user_id) if log.actor_user_id else None,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            action=log.action,
            changes=log.changes,
            ip_address=str(log.ip_address) if log.ip_address else None,
            created_at=log.created_at,
            entity_label=numbers.get(_file_id(log.entity_type, log.entity_id)),  # type: ignore[arg-type]
        )
        for log in logs
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)
