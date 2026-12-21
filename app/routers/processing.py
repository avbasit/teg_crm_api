"""Processing & Tracking: processing files and each programme's stage list.

Rights: menu ``processing.files`` (see ``processing_service``) and
``settings.processing_stages`` (view the stage lists; edit = change them: Super Admin).
"""

import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.common import ErrorResponse, Page
from app.schemas.processing import (
    ApplicantIn,
    ApplicantUpdate,
    AssignIn,
    BoardOut,
    FileCreate,
    FileDetail,
    FileListItem,
    FileOpen,
    FileStatus,
    FileTaskIn,
    FileTaskOut,
    FileTaskUpdate,
    FileUpdate,
    NoteIn,
    ProcessingOptions,
    ReferenceIn,
    StageListOut,
    StageListSave,
    StageListSummary,
    StageMoveIn,
    StatusIn,
    TimelineEntry,
)
from app.services import processing_board, processing_service, stage_template_service
from app.services.processing_service import ListFilters

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
MENU = processing_service.MENU
STAGES = "settings.processing_stages"
ERRORS = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
VIEW = RequirePermission(MENU, "view")
EDIT = RequirePermission(MENU, "edit")


# --- Stage lists ---------------------------------------------------------------------------


@router.get(
    "/settings/processing-stages",
    response_model=list[StageListSummary],
    dependencies=[RequirePermission(STAGES, "view")],
)
async def stage_lists(current: CurrentUserDep, session: DbSession) -> list[StageListSummary]:
    """Every programme with the size of its stage list and its open files."""
    return await stage_template_service.summaries(session, current)


@router.get(
    "/settings/processing-stages/{program_id}",
    response_model=StageListOut,
    responses=ERRORS,
    dependencies=[RequirePermission(STAGES, "view")],
)
async def stage_list(
    program_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> StageListOut:
    """A programme's current stage list."""
    return await stage_template_service.stage_list(session, current, program_id)


@router.put(
    "/settings/processing-stages/{program_id}",
    response_model=StageListOut,
    responses=ERRORS,
    dependencies=[RequirePermission(STAGES, "edit")],
)
async def save_stage_list(
    program_id: uuid.UUID,
    body: StageListSave,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> StageListOut:
    """Replace the programme's stages, in order.

    Files already opened keep the stage list they were opened with: if any file uses the
    current version, a new version is made for files opened from now on.
    """
    return await stage_template_service.save(session, request, current, program_id, body)


# --- Files ---------------------------------------------------------------------------------


@router.get("/processing/options", response_model=ProcessingOptions, dependencies=[VIEW])
async def options(current: CurrentUserDep, session: DbSession) -> ProcessingOptions:
    """Programmes, offices and staff for opening and assigning files."""
    return await processing_service.options(session, current)


@router.get("/processing/files", response_model=Page[FileListItem], dependencies=[VIEW])
async def list_files(  # noqa: PLR0913 - one parameter per filter
    current: CurrentUserDep,
    session: DbSession,
    mine: bool = False,
    program_id: uuid.UUID | None = None,
    office_id: uuid.UUID | None = None,
    case_manager_id: uuid.UUID | None = None,
    partner_id: uuid.UUID | None = None,
    status_: Annotated[FileStatus | None, Query(alias="status")] = None,
    state: Literal["open", "closed", "overdue"] | None = None,
    opened_from: date | None = None,
    opened_to: date | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[FileListItem]:
    """Files you can see, newest first. ``mine`` = files you manage, support or sold."""
    total, items = await processing_service.list_files(
        session,
        current,
        ListFilters(
            mine=mine,
            program_id=program_id,
            office_id=office_id,
            case_manager_id=case_manager_id,
            partner_id=partner_id,
            status=status_,
            state=state,
            opened_from=opened_from,
            opened_to=opened_to,
            search=search,
            limit=limit,
            offset=offset,
        ),
    )
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "/processing/files",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
)
async def create_file(
    body: FileCreate, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """New file for a client without a won lead (Head of Processing and up)."""
    return await processing_service.create_manual(session, request, current, body)


@router.get(
    "/leads/{lead_id}/processing-files",
    response_model=list[FileListItem],
    responses=ERRORS,
    dependencies=[VIEW],
)
async def lead_files(
    lead_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> list[FileListItem]:
    """Every processing file of this lead's person."""
    return await processing_service.lead_files(session, current, lead_id)


@router.post(
    "/leads/{lead_id}/processing-files",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
)
async def open_file(
    lead_id: uuid.UUID,
    body: FileOpen,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Open a processing file from a won lead (client, programme, owner and partner carry over)."""
    return await processing_service.open_from_lead(session, request, current, lead_id, body)


@router.get(
    "/processing/files/{file_id}", response_model=FileDetail, responses=ERRORS, dependencies=[VIEW]
)
async def get_file(file_id: uuid.UUID, current: CurrentUserDep, session: DbSession) -> FileDetail:
    """File 360."""
    return await processing_service.detail(session, current, file_id)


@router.patch(
    "/processing/files/{file_id}", response_model=FileDetail, responses=ERRORS, dependencies=[EDIT]
)
async def update_file(
    file_id: uuid.UUID,
    body: FileUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Change a file's details."""
    return await processing_service.update(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/assign",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "assign")],
)
async def assign_file(
    file_id: uuid.UUID,
    body: AssignIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Name the case manager and support staff."""
    return await processing_service.assign(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/stage",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def move_stage(
    file_id: uuid.UUID,
    body: StageMoveIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Move the file to another stage (exit criteria and required stages apply)."""
    return await processing_service.move_stage(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/status",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[VIEW],  # Compliance holds files without edit rights (P6)
)
async def set_status(
    file_id: uuid.UUID,
    body: StatusIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Change the file's status."""
    return await processing_service.set_status(session, request, current, file_id, body)


@router.get(
    "/processing/files/{file_id}/timeline",
    response_model=list[TimelineEntry],
    responses=ERRORS,
    dependencies=[VIEW],
)
async def file_timeline(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> list[TimelineEntry]:
    """The file's timeline, newest first."""
    return await processing_service.timeline(session, current, file_id)


@router.post(
    "/processing/files/{file_id}/notes",
    response_model=TimelineEntry,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def add_note(
    file_id: uuid.UUID, body: NoteIn, current: CurrentUserDep, session: DbSession
) -> TimelineEntry:
    """Add a note to the file timeline."""
    return await processing_service.add_note(session, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/applicants",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def add_applicant(
    file_id: uuid.UUID,
    body: ApplicantIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Add a dependant (spouse, child, parent, sibling)."""
    return await processing_service.add_applicant(session, request, current, file_id, body)


@router.patch(
    "/processing/applicants/{applicant_id}",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def update_applicant(
    applicant_id: uuid.UUID,
    body: ApplicantUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Change an applicant's details."""
    return await processing_service.update_applicant(session, request, current, applicant_id, body)


@router.delete(
    "/processing/applicants/{applicant_id}",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def remove_applicant(
    applicant_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """Remove a dependant added by mistake."""
    return await processing_service.remove_applicant(session, request, current, applicant_id)


@router.post(
    "/processing/files/{file_id}/references",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def add_reference(
    file_id: uuid.UUID,
    body: ReferenceIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Record a government number (receipt, CIU file no., I-526E receipt...)."""
    return await processing_service.add_reference(session, request, current, file_id, body)


@router.delete(
    "/processing/references/{reference_id}",
    response_model=FileDetail,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def remove_reference(
    reference_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileDetail:
    """Remove a government number entered by mistake."""
    return await processing_service.remove_reference(session, request, current, reference_id)


# --- Pipeline board and file tasks (P2) ----------------------------------------------------


@router.get("/processing/board", response_model=BoardOut, dependencies=[VIEW])
async def pipeline_board(
    current: CurrentUserDep,
    session: DbSession,
    program_id: uuid.UUID | None = None,
    mine: bool = False,
    case_manager_id: uuid.UUID | None = None,
    office_id: uuid.UUID | None = None,
) -> BoardOut:
    """One programme's open files by stage (the busiest programme when none is given)."""
    return await processing_board.board(
        session,
        current,
        program_id,
        mine=mine,
        case_manager_id=case_manager_id,
        office_id=office_id,
    )


@router.post(
    "/processing/files/{file_id}/tasks",
    response_model=FileDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[EDIT],
)
async def add_file_task(
    file_id: uuid.UUID,
    body: FileTaskIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileDetail:
    """Add a task to the file (for the case manager unless someone else is named)."""
    return await processing_service.add_file_task(session, request, current, file_id, body)


@router.patch(
    "/processing/tasks/{task_id}",
    response_model=FileTaskOut,
    responses=ERRORS,
    dependencies=[VIEW],
)
async def update_file_task(
    task_id: uuid.UUID,
    body: FileTaskUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileTaskOut:
    """Complete, reopen or move a file task (its assignee, or anyone who can work on files)."""
    return await processing_service.update_file_task(session, request, current, task_id, body)
