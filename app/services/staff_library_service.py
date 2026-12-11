"""Marketing material for TEG staff: a library mirrored from Google Drive.

The files live on the Shared Drive under ``Staff Marketing Material``. It has nothing to
do with the partner material (``partner_marketing_service``): its own folder, table and
menu. Whatever folders and subfolders exist there are shown as they are. Files can be
any type.

Drive is the source of truth. :func:`sync` walks the folder tree and mirrors it into
``library_items`` (new, changed, renamed, moved and deleted files and folders). It runs
from the scheduled ``marketing`` job, when the page opens (at most every few minutes),
and on "Check Drive now". Super Admins, Administrators and Marketing Managers can also
upload, create folders and remove things in the CRM (menu rights on
``marketing_material``).

Downloads go through the API in parts of at most 3 MB, because Vercel caps a response
at about 4.5 MB. Google Docs, Sheets and Slides have no file to download; they open in
Google Drive.
"""

import copy
import logging
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import invalid, not_found
from app.integrations.drive import FOLDER_MIME, DriveError, DriveFile, get_drive
from app.models.library import LibraryItem
from app.models.organization import Organization
from app.repositories.audit_repository import add_audit_log
from app.services import partner_email, partner_service
from app.services.access import CurrentUser

log = logging.getLogger(__name__)

ROOT_FOLDER = "Staff Marketing Material"
PART_BYTES = 3 * 1024 * 1024  # under Vercel's ~4.5 MB response cap
MAX_UPLOAD_MB = 100
MAX_DOWNLOAD_MB = 250  # bigger files open in Google Drive instead
SYNC_EVERY = timedelta(minutes=5)
MAX_DEPTH = 12
GOOGLE_APPS = "application/vnd.google-apps."
SHORTCUT = "application/vnd.google-apps.shortcut"


def _now() -> datetime:
    return datetime.now(UTC)


def drive_url(drive_id: str | None, *, folder: bool = False) -> str | None:
    """A link to open the file or folder in Google Drive."""
    if not drive_id:
        return None
    if folder:
        return f"https://drive.google.com/drive/folders/{drive_id}"
    return f"https://drive.google.com/open?id={drive_id}"


def kind_of(mime_type: str | None, name: str) -> str:
    """A rough kind for the icon and the preview: pdf, image, video, google, office or other."""
    mime = mime_type or ""
    lower = name.lower()
    if mime == "application/pdf" or lower.endswith(".pdf"):
        return "pdf"
    if mime.startswith(GOOGLE_APPS):
        return "google"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if lower.endswith((".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".txt")):
        return "office"
    if lower.endswith((".zip", ".rar", ".7z")):
        return "archive"
    return "other"


def _parts(size: int | None) -> int:
    return max(1, -(-(size or 0) // PART_BYTES))


# --- Drive folder --------------------------------------------------------------------------------


def _config(org: Organization) -> dict[str, Any]:
    return copy.deepcopy((org.settings or {}).get("library") or {})


def _save_config(org: Organization, config: dict[str, Any]) -> None:
    # Deep copies on both sides: SQLAlchemy only writes JSON it sees as a different value.
    settings = copy.deepcopy(org.settings or {})
    settings["library"] = copy.deepcopy(config)
    org.settings = settings


async def ensure_root(session: AsyncSession, org: Organization) -> str:
    """The ``Staff Marketing Material`` folder on the Shared Drive (created once)."""
    config = _config(org)
    if not config.get("root"):
        drive = get_drive()
        config["root"] = await drive.create_folder(ROOT_FOLDER, drive.root_folder_id)
        _save_config(org, config)
        await session.commit()
    return str(config["root"])


# --- Picking up changes from Drive ---------------------------------------------------------------


async def _walk(root: str) -> dict[str, DriveFile]:
    """Every file and folder under ``root`` (breadth first, one listing per level)."""
    drive = get_drive()
    found: dict[str, DriveFile] = {}
    level = [root]
    for _ in range(MAX_DEPTH):
        if not level:
            break
        scanned = set(level)
        children = await drive.list_children(level)
        level = []
        for item in children:
            if item.id in found or item.mime_type == SHORTCUT:
                continue
            parent = next((p for p in item.parents if p in scanned), item.parents[0])
            item = replace(item, parents=[parent])
            found[item.id] = item
            if item.mime_type == FOLDER_MIME:
                level.append(item.id)
    return found


async def sync(session: AsyncSession, org: Organization) -> dict[str, int]:
    """Mirror the Drive folder tree into ``library_items``.

    Raises:
        DriveError: Drive is not set up or did not answer.
    """
    root = await ensure_root(session, org)
    listed = await _walk(root)
    counts = {"added": 0, "updated": 0, "removed": 0}
    known = (
        await session.scalars(
            select(LibraryItem).where(
                LibraryItem.organization_id == org.id, LibraryItem.drive_id.is_not(None)
            )
        )
    ).all()
    for item in known:
        file = listed.pop(item.drive_id or "", None)
        if file is None:
            if item.status == "active":
                item.status, item.removed_at = "removed", _now()
                counts["removed"] += 1
            continue
        before = (item.name, item.parent_drive_id, item.md5, item.status)
        if item.status != "active":
            item.status, item.removed_at = "active", None  # restored from the bin
        item.name, item.parent_drive_id = file.name, file.parents[0]
        item.is_folder = file.mime_type == FOLDER_MIME
        item.mime_type = None if item.is_folder else file.mime_type
        item.size_bytes = None if item.is_folder else (file.size or None)
        item.md5 = file.md5
        if before != (item.name, item.parent_drive_id, item.md5, item.status):
            counts["updated"] += 1
    for file in listed.values():
        folder = file.mime_type == FOLDER_MIME
        session.add(
            LibraryItem(
                organization_id=org.id,
                drive_id=file.id,
                parent_drive_id=file.parents[0],
                is_folder=folder,
                name=file.name,
                mime_type=None if folder else file.mime_type,
                size_bytes=None if folder else (file.size or None),
                md5=file.md5,
                status="active",
                source="drive",
            )
        )
        counts["added"] += 1
    config = _config(org)
    config["synced_at"] = _now().isoformat()
    _save_config(org, config)
    await session.commit()
    return counts


async def sync_if_stale(session: AsyncSession, org: Organization) -> str | None:
    """Sync when the last one is older than a few minutes; returns a problem, if any."""
    synced = _config(org).get("synced_at")
    if synced and _now() - datetime.fromisoformat(synced) < SYNC_EVERY:
        return None
    try:
        await sync(session, org)
    except DriveError as exc:
        await session.rollback()
        log.warning("Library sync failed: %s", exc)
        return "Google Drive didn't answer, so files added in Drive may not show yet."
    return None


async def run_job(session: AsyncSession) -> dict[str, object]:
    """Scheduled job: sync every organisation's library."""
    results: dict[str, object] = {}
    orgs = (await session.execute(select(Organization.id, Organization.slug))).all()
    for org_id, slug in orgs:
        org = await session.get(Organization, org_id)
        assert org is not None
        await session.refresh(org)
        try:
            results[slug] = await sync(session, org)
        except DriveError as exc:
            await session.rollback()
            log.warning("Library sync failed for %s: %s", slug, exc)
            results[slug] = {"error": str(exc)[:200]}
    return results


# --- The page ------------------------------------------------------------------------------------


def _downloadable(item: LibraryItem) -> bool:
    mime = item.mime_type or ""
    return (
        not item.is_folder
        and not mime.startswith(GOOGLE_APPS)
        and (item.size_bytes or 0) <= MAX_DOWNLOAD_MB * 1024 * 1024
    )


def item_out(item: LibraryItem, parent_id: uuid.UUID | None) -> dict[str, Any]:
    """A folder or file for the page."""
    return {
        "id": item.id,
        "parent_id": parent_id,
        "is_folder": item.is_folder,
        "name": item.name,
        "mime_type": item.mime_type,
        "kind": "folder" if item.is_folder else kind_of(item.mime_type, item.name),
        "size_bytes": item.size_bytes,
        "source": item.source,
        "updated_at": item.updated_at,
        "downloadable": _downloadable(item),
        "drive_url": drive_url(item.drive_id, folder=item.is_folder),
    }


async def _active(session: AsyncSession, organization_id: uuid.UUID) -> list[LibraryItem]:
    return list(
        (
            await session.scalars(
                select(LibraryItem).where(
                    LibraryItem.organization_id == organization_id,
                    LibraryItem.status == "active",
                )
            )
        ).all()
    )


async def overview(
    session: AsyncSession, current: CurrentUser, *, force: bool = False
) -> dict[str, Any]:
    """Every folder and file, flat (the page builds the tree from ``parent_id``)."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    problem = None
    if force:
        try:
            await sync(session, org)
        except DriveError as exc:
            await session.rollback()
            raise partner_service.drive_unavailable(exc) from exc
    else:
        problem = await sync_if_stale(session, org)
    await session.refresh(org)
    config = _config(org)
    items = await _active(session, org.id)
    folder_ids = {i.drive_id: i.id for i in items if i.is_folder and i.drive_id}
    root = config.get("root")
    shown = [i for i in items if i.parent_drive_id == root or i.parent_drive_id in folder_ids]
    return {
        "synced_at": config.get("synced_at"),
        "problem": problem,
        "folder_url": drive_url(root, folder=True),
        "max_upload_mb": MAX_UPLOAD_MB,
        "items": [item_out(i, folder_ids.get(i.parent_drive_id)) for i in shown],
    }


async def _folder_drive_id(
    session: AsyncSession, org: Organization, folder_id: uuid.UUID | None
) -> str:
    """The Drive ID of a library folder (``None`` is the top level)."""
    if folder_id is None:
        return await ensure_root(session, org)
    folder = await session.get(LibraryItem, folder_id)
    if (
        folder is None
        or folder.organization_id != org.id
        or not folder.is_folder
        or folder.status != "active"
        or not folder.drive_id
    ):
        raise not_found("Folder")
    return folder.drive_id


def _clean_name(name: str) -> str:
    return " ".join(name.replace("/", "-").split())[:200]


async def create_folder(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    *,
    name: str,
    parent_id: uuid.UUID | None,
) -> LibraryItem:
    """Create a folder in Drive and in the library."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    clean = _clean_name(name)
    if not clean:
        raise invalid("name_required", "Enter a folder name.")
    try:
        parent = await _folder_drive_id(session, org, parent_id)
        drive_id = await get_drive().create_folder(clean, parent)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    folder = LibraryItem(
        organization_id=org.id,
        drive_id=drive_id,
        parent_drive_id=parent,
        is_folder=True,
        name=clean,
        status="active",
        source="upload",
        created_by_user_id=current.user.id,
    )
    session.add(folder)
    await session.flush()
    _audit(session, request, current, folder, "create")
    await session.commit()
    return folder


async def start_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    *,
    parent_id: uuid.UUID | None,
    file_name: str,
    mime_type: str,
    size_bytes: int,
) -> partner_service.UploadTicket:
    """Open a Drive upload into a library folder (any file type, up to 100 MB)."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    if size_bytes <= 0 or size_bytes > MAX_UPLOAD_MB * 1024 * 1024:
        raise invalid(
            "file_size",
            f"Files can be up to {MAX_UPLOAD_MB} MB here. Put bigger files straight into "
            "the Google Drive folder.",
        )
    name = _clean_name(file_name)
    if not name:
        raise invalid("name_required", "The file has no name.")
    mime = (mime_type or "").strip() or "application/octet-stream"
    try:
        parent = await _folder_drive_id(session, org, parent_id)
        origin = request.headers.get("origin") or partner_email.web_link("")
        url = await get_drive().start_upload(name, mime, size_bytes, parent, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    item = LibraryItem(
        organization_id=org.id,
        parent_drive_id=parent,
        name=name,
        mime_type=mime,
        size_bytes=size_bytes,
        status="pending",
        source="upload",
        created_by_user_id=current.user.id,
    )
    session.add(item)
    await session.commit()
    return partner_service.UploadTicket(document_id=item.id, upload_url=url)


async def complete_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    item_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """Check what Google received (right folder, right size) and show it in the library."""
    item = await session.get(LibraryItem, item_id)
    if item is None or item.organization_id != current.organization_id or item.status != "pending":
        raise not_found("Upload")
    try:
        file = await get_drive().get_file(drive_file_id)
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if item.parent_drive_id not in file.parents or file.size != item.size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    picked_up = await session.scalar(
        select(LibraryItem).where(LibraryItem.drive_id == drive_file_id)
    )
    if picked_up is not None:  # a sync found it first: keep that row, credit the uploader
        await session.delete(item)
        picked_up.source, picked_up.created_by_user_id = "upload", current.user.id
        await session.commit()
        return
    item.drive_id, item.md5, item.status = drive_file_id, file.md5, "active"
    item.mime_type = file.mime_type or item.mime_type
    _audit(session, request, current, item, "create")
    await session.commit()


async def remove(
    session: AsyncSession, request: Request, current: CurrentUser, item_id: uuid.UUID
) -> None:
    """Move a file or folder (with everything in it) to the Drive bin."""
    item = await session.get(LibraryItem, item_id)
    if item is None or item.organization_id != current.organization_id or item.status != "active":
        raise not_found("Item")
    try:
        if item.drive_id:
            await get_drive().delete(item.drive_id)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    gone = {item.drive_id}
    now = _now()
    item.status, item.removed_at = "removed", now
    if item.is_folder:  # everything inside goes with it
        rest = await _active(session, current.organization_id)
        changed = True
        while changed:
            changed = False
            for child in rest:
                if child.status == "active" and child.parent_drive_id in gone:
                    child.status, child.removed_at = "removed", now
                    gone.add(child.drive_id)
                    changed = True
    _audit(session, request, current, item, "delete")
    await session.commit()


def _audit(
    session: AsyncSession, request: Request, current: CurrentUser, item: LibraryItem, action: str
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="library_item",
        entity_id=item.id,
        action=action,
        changes={"name": item.name, "folder": item.is_folder},
        request=request,
    )


@dataclass
class Part:
    """One part of a file download."""

    file_name: str
    content: bytes
    parts: int


async def download(
    session: AsyncSession, current: CurrentUser, item_id: uuid.UUID, part: int
) -> Part:
    """A part of a library file (header ``X-Parts`` says how many there are)."""
    item = await session.get(LibraryItem, item_id)
    if (
        item is None
        or item.organization_id != current.organization_id
        or item.status != "active"
        or not item.drive_id
    ):
        raise not_found("File")
    if not _downloadable(item):
        raise invalid("open_in_drive", "Open this file in Google Drive.")
    parts = _parts(item.size_bytes)
    if part < 0 or part >= parts:
        raise invalid("invalid_part", "That part of the file doesn't exist.")
    start = part * PART_BYTES
    end = min(item.size_bytes or 0, start + PART_BYTES) - 1
    try:
        content = (
            await get_drive().download_range(item.drive_id, start, end) if end >= start else b""
        )
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    return Part(item.name, content, parts)
