"""`/library`: marketing material for TEG staff (menu ``marketing_material``).

Every role can view and download; Super Admin, Administrator and Marketing Manager can
upload, create folders and remove (create / delete rights) and check Drive now (edit).
Unrelated to the partner material under ``/b2b/marketing``.
"""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response, status

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.routers.partner import ERRORS
from app.schemas.library import LibraryFolderIn, LibraryItemOut, LibraryOut, LibraryUploadStart
from app.schemas.partners import MarketingUploadComplete, UploadTicketOut
from app.services import staff_library_service

router = APIRouter(prefix="/library", tags=["library"])
MENU = "marketing_material"


@router.get(
    "",
    response_model=LibraryOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "view")],
    summary="Staff marketing material",
)
async def library(current: CurrentUserDep, session: DbSession) -> LibraryOut:
    """Every folder and file (Drive is checked when the last check is a few minutes old)."""
    return LibraryOut.model_validate(await staff_library_service.overview(session, current))


@router.post(
    "/sync",
    response_model=LibraryOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "edit")],
    summary="Check Drive now",
)
async def library_sync(current: CurrentUserDep, session: DbSession) -> LibraryOut:
    """Pick up files and folders added, changed or removed in Drive right away."""
    return LibraryOut.model_validate(
        await staff_library_service.overview(session, current, force=True)
    )


@router.post(
    "/folders",
    response_model=LibraryItemOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
    summary="Create a folder",
)
async def library_folder(
    body: LibraryFolderIn, request: Request, current: CurrentUserDep, session: DbSession
) -> LibraryItemOut:
    """Create a folder (in Google Drive too)."""
    folder = await staff_library_service.create_folder(
        session, request, current, name=body.name, parent_id=body.parent_id
    )
    return LibraryItemOut.model_validate(staff_library_service.item_out(folder, body.parent_id))


@router.post(
    "/uploads",
    response_model=UploadTicketOut,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
    summary="Start an upload",
)
async def library_upload(
    body: LibraryUploadStart, request: Request, current: CurrentUserDep, session: DbSession
) -> UploadTicketOut:
    """Open a Drive upload into a folder; the browser then sends the file to Google."""
    ticket = await staff_library_service.start_upload(
        session,
        request,
        current,
        parent_id=body.parent_id,
        file_name=body.file_name,
        mime_type=body.mime_type,
        size_bytes=body.size_bytes,
    )
    return UploadTicketOut(document_id=ticket.document_id, upload_url=ticket.upload_url)


@router.post(
    "/uploads/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "create")],
    summary="Finish an upload",
)
async def library_upload_complete(
    body: MarketingUploadComplete, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Check what Google received and show it in the library."""
    await staff_library_service.complete_upload(
        session, request, current, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "delete")],
    summary="Remove a file or folder",
)
async def library_remove(
    item_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Move it (and anything inside) to the Drive bin, recoverable for 30 days."""
    await staff_library_service.remove(session, request, current, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{item_id}/file",
    responses=ERRORS,
    dependencies=[RequirePermission(MENU, "view")],
    summary="Download a file",
)
async def library_file(
    item_id: uuid.UUID,
    current: CurrentUserDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of the file (header ``X-Parts`` says how many); the browser joins them."""
    got = await staff_library_service.download(session, current, item_id, part)
    return Response(
        content=got.content,
        media_type="application/octet-stream",
        headers={
            "X-Parts": str(got.parts),
            "X-File-Name": quote(got.file_name),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
