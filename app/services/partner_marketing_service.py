"""Marketing material for partners: flyers, process flows and document checklists.

The files live on the B2B Shared Drive under ``Marketing Material/<programme>/Flyers``,
``.../Process flow`` and ``.../Document checklist``. Staff upload them in the CRM, or drop
PDFs into those folders: :func:`sync` picks up new, changed, renamed, moved and deleted
files (run by the scheduled job, when the staff page opens, and on "Check Drive now").
Drive is the source of truth; the table mirrors it.

Every programme offered to partners gets its folders as soon as it is added or offered
(:func:`programme_saved`), and its Drive folder follows the programme's name.

Partners see the material of the programmes in their *active* agreements, once they
have accepted the usage terms. Downloads go through the API in parts of at most 3 MB,
because Vercel caps a response at about 4.5 MB.
"""

import asyncio
import copy
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, invalid, not_found
from app.integrations.drive import DriveError, DriveFile, get_drive
from app.models.configuration import Program
from app.models.organization import Organization
from app.models.partners import (
    MarketingDownload,
    MarketingMaterial,
    Partner,
    PartnerAgreement,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.repositories.audit_repository import add_audit_log
from app.services import partner_email, partner_service
from app.services.access import CurrentUser
from app.services.partner_auth_service import PartnerContext

log = logging.getLogger(__name__)

KINDS = ("flyer", "process_flow", "document_checklist")
KIND_FOLDER = {
    "flyer": "Flyers",
    "process_flow": "Process flow",
    "document_checklist": "Document checklist",
}
KIND_LABEL = {
    "flyer": "Flyer",
    "process_flow": "Process flow",
    "document_checklist": "Document checklist",
}
ROOT_FOLDER = "Marketing Material"
PDF = "application/pdf"
PART_BYTES = 3 * 1024 * 1024  # under Vercel's ~4.5 MB response cap
SYNC_EVERY = timedelta(minutes=5)
TERMS = (
    "Use this material only to promote TEG programmes to prospective clients.",
    "You may add your own name, logo and contact details to the flyers. Keep the process "
    "flow documents and document checklists exactly as TEG issued them.",
    "Don't change prices, fees, timelines, eligibility requirements or any legal or "
    "government information.",
    "Don't present yourself as TEG or as a government body, and don't promise outcomes.",
    "Use only the latest version from this page; stop using anything TEG replaces or withdraws.",
    "Follow the advertising and data-protection rules of each country where you use it.",
)


def _now() -> datetime:
    return datetime.now(UTC)


def folder_url(folder_id: str | None) -> str | None:
    """A link to open the folder in Google Drive (staff only)."""
    return f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else None


def _title(file_name: str) -> str:
    stem = file_name[:-4] if file_name.lower().endswith(".pdf") else file_name
    return stem.strip() or "Untitled"


def _parts(size: int | None) -> int:
    return max(1, -(-(size or 0) // PART_BYTES))


# --- Drive folders -------------------------------------------------------------------------------


def _config(org: Organization) -> dict[str, Any]:
    return copy.deepcopy(((org.settings or {}).get("b2b") or {}).get("marketing") or {})


def _save_config(org: Organization, config: dict[str, Any]) -> None:
    # Deep copies on both sides: SQLAlchemy only writes JSON it sees as a different value.
    settings = copy.deepcopy(org.settings or {})
    settings.setdefault("b2b", {})["marketing"] = copy.deepcopy(config)
    org.settings = settings


async def programmes(session: AsyncSession, organization_id: uuid.UUID) -> list[Program]:
    """Programmes that get material: those offered to partners, plus any that have material."""
    offered = await partner_service.active_programs(session, organization_id)
    with_material = (
        await session.scalars(
            select(Program).where(
                Program.id.in_(
                    select(MarketingMaterial.program_id).where(
                        MarketingMaterial.organization_id == organization_id,
                        MarketingMaterial.status == "active",
                    )
                )
            )
        )
    ).all()
    seen = {p.id for p in offered}
    return sorted([*offered, *(p for p in with_material if p.id not in seen)], key=lambda p: p.name)


async def ensure_folders(
    session: AsyncSession, org: Organization, progs: list[Program]
) -> dict[str, Any]:
    """Create ``Marketing Material/<programme>/<kind folder>`` for each programme, once.

    Folders are created in parallel and saved after each stage, so a first run that is
    cut short simply continues next time. A programme folder whose name no longer
    matches the programme (renamed in the CRM) is renamed in Drive.
    """
    drive = get_drive()
    config = _config(org)
    if not config.get("root"):
        config["root"] = await drive.create_folder(ROOT_FOLDER, drive.root_folder_id)
        config["programs"] = {}
        _save_config(org, config)
        await session.commit()
    folders: dict[str, dict[str, str]] = {
        k: dict(v) for k, v in (config.get("programs") or {}).items()
    }
    limit = asyncio.Semaphore(8)

    async def make(name: str, parent: str) -> str:
        async with limit:
            return await drive.create_folder(name, parent)

    missing = [p for p in progs if str(p.id) not in folders]
    created = await asyncio.gather(*(make(p.name, config["root"]) for p in missing))
    for program, folder_id in zip(missing, created, strict=True):
        folders[str(program.id)] = {"folder": folder_id, "name": program.name}
    if missing:
        config["programs"] = folders
        _save_config(org, config)
        await session.commit()

    wanted = [
        (pid, kind)
        for pid in (str(p.id) for p in progs)
        for kind in KINDS
        if kind not in folders[pid]
    ]
    created = await asyncio.gather(
        *(make(KIND_FOLDER[kind], folders[pid]["folder"]) for pid, kind in wanted)
    )
    for (pid, kind), folder_id in zip(wanted, created, strict=True):
        folders[pid][kind] = folder_id
    if wanted:
        config["programs"] = folders
        _save_config(org, config)
        await session.commit()

    renamed = [p for p in progs if folders[str(p.id)].get("name") != p.name]

    async def rename(program: Program) -> None:
        async with limit:
            await drive.rename(folders[str(program.id)]["folder"], program.name)

    await asyncio.gather(*(rename(p) for p in renamed))
    for program in renamed:
        folders[str(program.id)]["name"] = program.name
    if renamed:
        config["programs"] = folders
        _save_config(org, config)
        await session.commit()
    return config


def _offered(program: Program) -> bool:
    return program.is_active and program.offered_to_partners and not program.is_business_formation


async def programme_saved(session: AsyncSession, program: Program) -> None:
    """After a programme is added or changed: create or rename its folders straight away.

    Runs for programmes offered to partners, and for any that already have folders (so a
    rename reaches Drive). The programme is already saved; if Drive doesn't answer, the
    next sync (every 15 minutes, or when the page opens) catches up.
    """
    org = await session.get(Organization, program.organization_id)
    if org is None:
        return
    if not (_offered(program) or str(program.id) in (_config(org).get("programs") or {})):
        return
    try:
        await ensure_folders(session, org, [program])
    except DriveError as exc:
        log.warning("Marketing folders for programme %s not ready yet: %s", program.id, exc)


# --- Picking up files from Drive -----------------------------------------------------------------


@dataclass
class SyncResult:
    """What a sync changed."""

    added: list[MarketingMaterial] = field(default_factory=list)
    updated: list[MarketingMaterial] = field(default_factory=list)
    removed: int = 0

    def summary(self) -> dict[str, int]:
        """Counts for the API and the job log."""
        return {"added": len(self.added), "updated": len(self.updated), "removed": self.removed}


async def sync(session: AsyncSession, org: Organization) -> SyncResult:
    """Mirror the programme folders on Drive into ``marketing_materials`` and tell partners.

    Raises:
        DriveError: Drive is not set up or did not answer.
    """
    progs = await programmes(session, org.id)
    config = await ensure_folders(session, org, progs)
    folder_of: dict[str, tuple[uuid.UUID, str]] = {}
    for pid, folders in (config.get("programs") or {}).items():
        for kind in KINDS:
            if kind in folders:
                folder_of[folders[kind]] = (uuid.UUID(pid), kind)
    listed: dict[str, tuple[uuid.UUID, str, DriveFile]] = {}
    for file in await get_drive().list_in_folders(list(folder_of)):
        parent = next((p for p in file.parents if p in folder_of), None)
        if parent and file.mime_type == PDF:
            listed[file.id] = (*folder_of[parent], file)

    result = SyncResult()
    known = (
        await session.scalars(
            select(MarketingMaterial).where(
                MarketingMaterial.organization_id == org.id,
                MarketingMaterial.drive_file_id.is_not(None),
            )
        )
    ).all()
    watched = {program_id for program_id, _ in folder_of.values()}
    for material in known:
        entry = listed.pop(material.drive_file_id or "", None)
        if entry is None:
            if material.status == "active" and material.program_id in watched:
                material.status, material.removed_at = "removed", _now()
                result.removed += 1
            continue
        program_id, kind, file = entry
        changed = material.md5 is not None and file.md5 is not None and material.md5 != file.md5
        if material.status != "active":
            material.status, material.removed_at = "active", None  # restored from the bin
            result.added.append(material)
        elif changed:
            result.updated.append(material)
        material.program_id, material.kind = program_id, kind
        material.file_name, material.title = file.name, _title(file.name)
        material.size_bytes, material.md5 = file.size, file.md5
    for program_id, kind, file in listed.values():
        material = MarketingMaterial(
            organization_id=org.id,
            program_id=program_id,
            kind=kind,
            title=_title(file.name),
            file_name=file.name,
            size_bytes=file.size,
            md5=file.md5,
            drive_file_id=file.id,
            status="active",
            source="drive",
        )
        session.add(material)
        result.added.append(material)
    config["synced_at"] = _now().isoformat()
    _save_config(org, config)
    await session.flush()
    await notify(session, org, result.added, result.updated)
    await session.commit()
    return result


async def sync_if_stale(session: AsyncSession, org: Organization) -> str | None:
    """Sync when the last one is older than a few minutes; returns a problem, if any."""
    synced = _config(org).get("synced_at")
    if synced and _now() - datetime.fromisoformat(synced) < SYNC_EVERY:
        return None
    try:
        await sync(session, org)
    except DriveError as exc:
        await session.rollback()
        log.warning("Marketing sync failed: %s", exc)
        return "Google Drive didn't answer, so files added in Drive may not show yet."
    return None


async def run_job(session: AsyncSession) -> dict[str, object]:
    """Scheduled job: sync every organisation."""
    results: dict[str, object] = {}
    orgs = (await session.execute(select(Organization.id, Organization.slug))).all()
    for org_id, slug in orgs:
        org = await session.get(Organization, org_id)
        assert org is not None
        await session.refresh(org)  # fresh after a failed organisation's rollback
        try:
            results[slug] = (await sync(session, org)).summary()
        except DriveError as exc:
            await session.rollback()
            log.warning("Marketing sync failed for %s: %s", slug, exc)
            results[slug] = {"error": str(exc)[:200]}
    return results


# --- Who sees what -------------------------------------------------------------------------------


def _active_programme_links() -> Any:
    return (
        select(PartnerEngagement.partner_id, PartnerEngagementProgram.program_id)
        .join(PartnerEngagement, PartnerEngagement.id == PartnerEngagementProgram.engagement_id)
        .join(PartnerAgreement, PartnerAgreement.engagement_id == PartnerEngagement.id)
        .where(PartnerAgreement.status == "active")
    )


async def partner_programme_ids(session: AsyncSession, partner_id: uuid.UUID) -> set[uuid.UUID]:
    """Programmes in the partner's active agreements."""
    rows = await session.execute(
        _active_programme_links().where(PartnerEngagement.partner_id == partner_id)
    )
    return {program_id for _, program_id in rows.all()}


async def notify(
    session: AsyncSession,
    org: Organization,
    added: list[MarketingMaterial],
    updated: list[MarketingMaterial],
) -> int:
    """Email each partner (once) about new or updated material for their programmes."""
    changes = [(m, "New") for m in added] + [(m, "Updated") for m in updated]
    if not changes:
        return 0
    program_ids = {m.program_id for m, _ in changes}
    names = dict(
        (
            await session.execute(
                select(Program.id, Program.name).where(Program.id.in_(program_ids))
            )
        ).all()
    )
    rows = await session.execute(
        _active_programme_links()
        .join(Partner, Partner.id == PartnerEngagement.partner_id)
        .where(
            Partner.organization_id == org.id,
            PartnerEngagementProgram.program_id.in_(program_ids),
        )
        .distinct()
    )
    programmes_of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for partner_id, program_id in rows.all():
        programmes_of[partner_id].add(program_id)

    from app.services.b2b_service import login_email

    sent = 0
    for partner_id, theirs in programmes_of.items():
        lines = [
            f"{label}: {names.get(m.program_id, 'Programme')} – {m.title} "
            f"({KIND_LABEL[m.kind].lower()})"
            for m, label in changes
            if m.program_id in theirs
        ]
        to = await login_email(session, partner_id)
        if not to or not lines:
            continue
        await partner_email.send(
            session,
            organization_id=org.id,
            to=to,
            template="partner_marketing",
            subject="New marketing material from TEG",
            paragraphs=[
                "There is new marketing material for your programmes in the Partner Portal:",
                *lines,
                "Open the Marketing material tab to preview and download it.",
            ],
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )
        sent += 1
    return sent


# --- Staff ---------------------------------------------------------------------------------------


def _material_out(material: MarketingMaterial, downloads: int = 0) -> dict[str, Any]:
    return {
        "id": material.id,
        "kind": material.kind,
        "title": material.title,
        "file_name": material.file_name,
        "size_bytes": material.size_bytes,
        "source": material.source,
        "updated_at": material.updated_at,
        "downloads": downloads,
    }


async def _active(session: AsyncSession, organization_id: uuid.UUID) -> list[MarketingMaterial]:
    return list(
        (
            await session.scalars(
                select(MarketingMaterial)
                .where(
                    MarketingMaterial.organization_id == organization_id,
                    MarketingMaterial.status == "active",
                )
                .order_by(MarketingMaterial.title)
            )
        ).all()
    )


async def staff_overview(
    session: AsyncSession, current: CurrentUser, *, force: bool = False
) -> dict[str, Any]:
    """The staff page: every programme with its flyers, process flows and checklists."""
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
    materials = await _active(session, org.id)
    counts: dict[uuid.UUID, int] = {}
    if materials:
        counts = dict(
            (
                await session.execute(
                    select(MarketingDownload.material_id, func.count())
                    .where(MarketingDownload.material_id.in_([m.id for m in materials]))
                    .group_by(MarketingDownload.material_id)
                )
            ).all()
        )
    folders = config.get("programs") or {}
    return {
        "synced_at": config.get("synced_at"),
        "problem": problem,
        "folder_url": folder_url(config.get("root")),
        "max_file_mb": int(partner_service.b2b_settings(org)["max_file_mb"]),
        "programmes": [
            {
                "id": program.id,
                "name": program.name,
                "folder_url": folder_url((folders.get(str(program.id)) or {}).get("folder")),
                "materials": [
                    _material_out(m, counts.get(m.id, 0))
                    for m in materials
                    if m.program_id == program.id
                ],
            }
            for program in await programmes(session, org.id)
        ],
    }


async def start_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    *,
    program_id: uuid.UUID,
    kind: str,
    file_name: str,
    mime_type: str,
    size_bytes: int,
) -> partner_service.UploadTicket:
    """Open a Drive upload into the programme's folder for that kind of material."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    limit_mb = int(partner_service.b2b_settings(org)["max_file_mb"])
    if kind not in KINDS:
        raise invalid("invalid_kind", "Choose Flyer, Process flow or Document checklist.")
    if mime_type != PDF:
        raise invalid("file_type", "Upload a PDF file.")
    if size_bytes <= 0 or size_bytes > limit_mb * 1024 * 1024:
        raise invalid("file_size", f"Files can be up to {limit_mb} MB.")
    program = await session.get(Program, program_id)
    if program is None or program.organization_id != org.id:
        raise not_found("Programme")
    name = file_name.strip().replace("/", "-") or f"{program.name} - {KIND_LABEL[kind]}.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    try:
        config = await ensure_folders(session, org, [program])
        folder = config["programs"][str(program.id)][kind]
        origin = request.headers.get("origin") or partner_email.web_link("")
        url = await get_drive().start_upload(name, PDF, size_bytes, folder, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    material = MarketingMaterial(
        organization_id=org.id,
        program_id=program.id,
        kind=kind,
        title=_title(name),
        file_name=name,
        size_bytes=size_bytes,
        status="pending",
        source="upload",
        uploaded_by_user_id=current.user.id,
    )
    session.add(material)
    await session.commit()
    return partner_service.UploadTicket(document_id=material.id, upload_url=url)


async def complete_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    material_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """Check what Google received (right folder, size, a real PDF), publish it, tell partners."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    material = await session.get(MarketingMaterial, material_id)
    if material is None or material.organization_id != org.id or material.status != "pending":
        raise not_found("Upload")
    expected = ((_config(org).get("programs") or {}).get(str(material.program_id)) or {}).get(
        material.kind
    )
    try:
        drive = get_drive()
        file = await drive.get_file(drive_file_id)
        head = await drive.download_range(drive_file_id, 0, 4) if expected in file.parents else b""
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if expected not in file.parents or file.size != material.size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    if not head.startswith(b"%PDF"):
        material.status = "removed"
        try:
            await drive.delete(drive_file_id)
        except DriveError:
            pass
        await session.commit()
        raise invalid("file_type", "That file isn't a valid PDF.")
    picked_up = await session.scalar(
        select(MarketingMaterial).where(MarketingMaterial.drive_file_id == drive_file_id)
    )
    if picked_up is not None:  # a sync found it first: keep that row, credit the uploader
        await session.delete(material)
        picked_up.source, picked_up.uploaded_by_user_id = "upload", current.user.id
        await session.commit()
        return
    material.drive_file_id, material.md5, material.status = drive_file_id, file.md5, "active"
    add_audit_log(
        session,
        organization_id=org.id,
        actor_user_id=current.user.id,
        entity_type="marketing_material",
        entity_id=material.id,
        action="create",
        changes={"title": material.title, "kind": material.kind},
        request=request,
    )
    await session.flush()
    await notify(session, org, [material], [])
    await session.commit()


async def remove(
    session: AsyncSession, request: Request, current: CurrentUser, material_id: uuid.UUID
) -> None:
    """Withdraw material: partners stop seeing it and the file goes to the Drive bin."""
    material = await session.get(MarketingMaterial, material_id)
    if (
        material is None
        or material.organization_id != current.organization_id
        or material.status != "active"
    ):
        raise not_found("Material")
    try:
        if material.drive_file_id:
            await get_drive().delete(material.drive_file_id)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    material.status, material.removed_at = "removed", _now()
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="marketing_material",
        entity_id=material.id,
        action="delete",
        changes={"title": material.title},
        request=request,
    )
    await session.commit()


# --- Partner -------------------------------------------------------------------------------------


async def partner_view(session: AsyncSession, context: PartnerContext) -> dict[str, Any]:
    """The Marketing material tab: the partner's programmes and their files."""
    ids = await partner_programme_ids(session, context.partner_id)
    progs = (
        (
            await session.scalars(select(Program).where(Program.id.in_(ids)).order_by(Program.name))
        ).all()
        if ids
        else []
    )
    materials = await _active(session, context.partner.organization_id)
    return {
        "terms": list(TERMS),
        "terms_accepted_at": context.partner.marketing_terms_accepted_at,
        "programmes": [
            {
                "id": program.id,
                "name": program.name,
                "folder_url": None,
                "materials": [_material_out(m) for m in materials if m.program_id == program.id],
            }
            for program in progs
        ],
    }


async def accept_terms(session: AsyncSession, context: PartnerContext) -> None:
    """Record that the partner accepted the usage terms (once)."""
    if context.partner.marketing_terms_accepted_at is None:
        context.partner.marketing_terms_accepted_at = _now()
        context.partner.marketing_terms_accepted_by = context.user.id
        await session.commit()


@dataclass
class Part:
    """One part of a file download."""

    material: MarketingMaterial
    content: bytes
    parts: int


async def _part(material: MarketingMaterial, part: int) -> Part:
    parts = _parts(material.size_bytes)
    if part < 0 or part >= parts or not material.drive_file_id:
        raise invalid("invalid_part", "That part of the file doesn't exist.")
    start = part * PART_BYTES
    end = min(material.size_bytes or 0, start + PART_BYTES) - 1
    try:
        content = await get_drive().download_range(material.drive_file_id, start, end)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    return Part(material, content, parts)


async def partner_download(
    session: AsyncSession, context: PartnerContext, material_id: uuid.UUID, part: int
) -> Part:
    """A part of a file the partner may see (the first part counts as a download)."""
    if context.partner.marketing_terms_accepted_at is None:
        raise AppError(409, "terms_required", "Please accept the usage terms first.")
    material = await session.get(MarketingMaterial, material_id)
    if (
        material is None
        or material.organization_id != context.partner.organization_id
        or material.status != "active"
        or material.program_id not in await partner_programme_ids(session, context.partner_id)
    ):
        raise not_found("Material")
    result = await _part(material, part)
    if part == 0:
        session.add(
            MarketingDownload(
                material_id=material.id,
                partner_id=context.partner_id,
                partner_user_id=context.user.id,
            )
        )
        await session.commit()
    return result


async def staff_download(
    session: AsyncSession, current: CurrentUser, material_id: uuid.UUID, part: int
) -> Part:
    """A part of a file, for the staff preview."""
    material = await session.get(MarketingMaterial, material_id)
    if (
        material is None
        or material.organization_id != current.organization_id
        or material.status != "active"
    ):
        raise not_found("Material")
    return await _part(material, part)
