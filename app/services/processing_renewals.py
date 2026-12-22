"""Processing P8 part 2a: renewals and the Business Formation link.

**Valid until** (decided 22 Dec 2026): each applicant has the date their visa, residence card
or passport expires. Anyone who works on files (``processing.files`` edit) sets it, also
on a completed file; not on a refused or withdrawn one. Reminders come from the alert
engine (:mod:`app.services.processing_alerts`): 90, 60 and 30 days before.

**Open renewal file**: from a completed file, or one at a *Renewal due* stage, once. The
new file is on the same client, programme, route, office and team; it copies the included
applicants (passport details, dates of birth) and, for each document still valid
(verified or submitted, not expired), a copy of its file in Drive, so archiving one file
never touches the other's documents. An archived file's documents are on TEG's hard
drive, so only the applicants are copied.

**Company** (PR-I3): a file on a programme that needs a company (Settings › Programmes)
links to its record in Business Formation; File 360 shows its licence renewal, CT and VAT
dates beside the applicants' valid-until dates, and the company shows its visa files.
"""

import uuid
from datetime import date, timedelta

from fastapi import Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import conflict, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.models.business import BusinessEntity, ComplianceEvent
from app.models.configuration import Program
from app.models.leads import Contact, Lead
from app.models.processing import (
    Applicant,
    DocumentVersion,
    FileDocument,
    ProcessingFile,
)
from app.repositories.audit_repository import add_audit_log
from app.schemas.processing import FileDetail, FileFields
from app.schemas.processing_renewals import (
    CompanyEvent,
    CompanyOptions,
    CompanyRef,
    FileLink,
    LinkedVisaFile,
    ProgrammeOption,
    RenewalApplicant,
    RenewalCounts,
    RenewalInfo,
    RenewalList,
    RenewalRow,
    ValidUntilSave,
)
from app.services import processing_alerts, processing_checklist, processing_documents
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_service import (
    CLOSED,
    HEAD_OFFICE_TZ,
    _activity,
    _create,
    _require_edit,
    _scoped,
    detail,
    get_file,
)

NOT_RENEWABLE = processing_alerts.NOT_RENEWABLE
STILL_VALID = ("verified", "submitted")
MAX_WINDOW = 365


def _today() -> date:
    return now_utc().astimezone(HEAD_OFFICE_TZ).date()


def _link(file: ProcessingFile) -> FileLink:
    return FileLink(
        id=file.id, file_number=file.file_number, status=file.status, opened_at=file.opened_at
    )


def can_renew(file: ProcessingFile) -> bool:
    """Completed, or still open at a *Renewal due* stage."""
    if file.status == "completed":
        return True
    stage = file.current_stage.name.lower() if file.current_stage else ""
    return file.status not in CLOSED and "renewal" in stage


def can_set_valid_until(current: CurrentUser, file: ProcessingFile) -> bool:
    """Set valid-until dates: edit right, on any file but a refused or withdrawn one."""
    return current.can("processing.files", "edit") and file.status not in NOT_RENEWABLE


async def renewals_of(session: AsyncSession, file_id: uuid.UUID) -> list[ProcessingFile]:
    """Files opened as renewals of this one (oldest first)."""
    return list(
        (
            await session.scalars(
                select(ProcessingFile)
                .where(ProcessingFile.renewal_of_file_id == file_id)
                .order_by(ProcessingFile.opened_at)
            )
        )
        .unique()
        .all()
    )


def _open_renewal(renewals: list[ProcessingFile]) -> ProcessingFile | None:
    return next((r for r in renewals if r.status not in NOT_RENEWABLE), None)


async def info(
    session: AsyncSession, file: ProcessingFile, applicants: list[Applicant]
) -> tuple[RenewalInfo, bool]:
    """File 360's renewal card, and whether a renewal file may be opened now."""
    earlier = (
        await session.get(ProcessingFile, file.renewal_of_file_id)
        if file.renewal_of_file_id
        else None
    )
    renewals = await renewals_of(session, file.id)
    dates = [a.valid_until for a in applicants if a.is_included and a.valid_until]
    card = RenewalInfo(
        renewal_of=_link(earlier) if earlier else None,
        renewals=[_link(r) for r in renewals],
        next_valid_until=min(dates) if dates else None,
    )
    return card, can_renew(file) and _open_renewal(renewals) is None


# --- Valid until -----------------------------------------------------------------------------


async def save_valid_until(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: ValidUntilSave,
) -> FileDetail:
    """Set (or clear) applicants' valid-until dates, then re-work the renewal reminders."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    if file.status in NOT_RENEWABLE:
        raise invalid("not_renewable", "A refused or withdrawn file has nothing to renew.")
    applicants = {
        a.id: a
        for a in (
            await session.scalars(select(Applicant).where(Applicant.file_id == file.id))
        ).all()
    }
    changes: dict[str, list[str | None]] = {}
    for item in body.items:
        applicant = applicants.get(item.applicant_id)
        if applicant is None:
            raise not_found("Applicant")
        if item.valid_until and item.valid_until.year < 2000:
            raise invalid("invalid_date", "That date doesn't look right.")
        if applicant.valid_until == item.valid_until:
            continue
        before = applicant.valid_until.isoformat() if applicant.valid_until else None
        after = item.valid_until.isoformat() if item.valid_until else None
        changes[applicant.full_name] = [before, after]
        applicant.valid_until = item.valid_until
    if changes:
        session.add(_activity(file, current, "valid_until_set", meta={"changes": changes}))
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="processing_file",
            entity_id=file.id,
            action="valid_until_set",
            changes=changes,
            request=request,
        )
        await session.flush()
        await processing_alerts.refresh_file(session, file)
    await session.commit()
    return await detail(session, current, file.id)


# --- Open renewal file -----------------------------------------------------------------------


async def open_renewal(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID
) -> FileDetail:
    """A new file renewing this one, with its applicants and the documents still valid."""
    _require_edit(current)
    old = await get_file(session, current, file_id)
    if not can_renew(old):
        raise invalid(
            "not_renewable",
            "Open a renewal file from a completed file, or one at a Renewal due stage.",
        )
    existing = _open_renewal(await renewals_of(session, old.id))
    if existing is not None:
        raise conflict("renewal_exists", f"A renewal file is already open: {existing.file_number}.")
    contact = await session.get(Contact, old.contact_id) if old.contact_id else None
    if contact is None:
        raise invalid("no_contact", "This file has no client record to renew.")
    lead = await session.get(Lead, old.lead_id) if old.lead_id else None
    program = await session.get(Program, old.program_id)
    if program is None or not program.is_active:
        raise invalid("programme_inactive", "The programme is no longer active.")
    assigner = current.can("processing.files", "assign")
    fields = FileFields(
        program_id=old.program_id,
        route_id=old.route_id,
        office_id=old.office_id,
        case_manager_user_id=old.case_manager_user_id if assigner else None,
        support_user_ids=[s.user_id for s in old.staff] if assigner else [],
        priority="normal",
        agent_of_record=old.agent_of_record,
    )
    new = await _create(
        session, request, current, fields, client_name=old.client_name, contact=contact, lead=lead
    )
    new.renewal_of_file_id = old.id
    new.business_entity_id = old.business_entity_id
    if old.case_manager_user_id and new.case_manager_user_id is None:
        new.case_manager_user_id = old.case_manager_user_id  # the case manager carries over
    await session.flush()
    copied = await _copy_applicants(session, old, new)
    await processing_checklist.sync(session, new, current.user.id, _today())
    documents = 0 if old.archived_at else await _copy_documents(session, old, new, copied)
    session.add(
        _activity(
            old,
            current,
            "renewal_opened",
            meta={"file_number": new.file_number, "file_id": str(new.id)},
        )
    )
    session.add(
        _activity(
            new,
            current,
            "opened_as_renewal",
            meta={
                "file_number": old.file_number,
                "file_id": str(old.id),
                "applicants": len(copied),
                "documents": documents,
            },
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=old.id,
        action="renewal_opened",
        changes={"renewal_file": new.file_number, "documents_copied": documents},
        request=request,
    )
    await session.flush()
    await processing_alerts.refresh_file(session, old)  # the reminders stop
    await session.commit()
    return await detail(session, current, new.id)


async def _copy_applicants(
    session: AsyncSession, old: ProcessingFile, new: ProcessingFile
) -> dict[uuid.UUID, Applicant]:
    """Copy the included applicants; returns new applicants by the old applicant's id."""
    olds = (
        await session.scalars(
            select(Applicant)
            .where(Applicant.file_id == old.id, Applicant.is_included.is_(True))
            .order_by(Applicant.sort_order, Applicant.created_at)
        )
    ).all()
    main = await session.scalar(
        select(Applicant).where(Applicant.file_id == new.id, Applicant.relationship_ == "main")
    )
    copied: dict[uuid.UUID, Applicant] = {}
    for position, applicant in enumerate(olds):
        if applicant.relationship_ == "main" and main is not None:
            target = main
        else:
            target = Applicant(file_id=new.id, relationship_=applicant.relationship_)
            session.add(target)
        target.full_name = applicant.full_name
        target.contact_id = applicant.contact_id or target.contact_id
        target.date_of_birth = applicant.date_of_birth
        target.nationality = applicant.nationality
        target.passport_number = applicant.passport_number
        target.passport_hash = applicant.passport_hash
        target.passport_expiry = applicant.passport_expiry
        target.sort_order = position
        copied[applicant.id] = target
    await session.flush()
    return copied


async def _copy_documents(
    session: AsyncSession,
    old: ProcessingFile,
    new: ProcessingFile,
    copied: dict[uuid.UUID, Applicant],
) -> int:
    """Copy each document still valid (and its current file in Drive) onto the new file."""
    today = _today()
    olds = (
        await session.scalars(
            select(FileDocument).where(
                FileDocument.file_id == old.id,
                FileDocument.deleted_at.is_(None),
                FileDocument.status.in_(STILL_VALID),
                or_(FileDocument.expires_on.is_(None), FileDocument.expires_on > today),
            )
        )
    ).all()
    if not olds:
        return 0
    targets = {
        (d.applicant_id, d.requirement_id): d
        for d in (
            await session.scalars(
                select(FileDocument).where(
                    FileDocument.file_id == new.id, FileDocument.deleted_at.is_(None)
                )
            )
        ).all()
        if d.requirement_id
    }
    count = 0
    drive = get_drive()
    for document in olds:
        if document.applicant_id is not None and document.applicant_id not in copied:
            continue  # the applicant isn't on the renewal
        version = await session.scalar(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.id, DocumentVersion.status == "active")
            .order_by(DocumentVersion.version.desc())
            .limit(1)
        )
        if version is None or not version.drive_file_id:
            continue
        applicant = copied[document.applicant_id] if document.applicant_id else None
        owner = applicant.id if applicant else None
        target = targets.get((owner, document.requirement_id)) if document.requirement_id else None
        if target is None:
            target = FileDocument(
                file_id=new.id,
                applicant_id=owner,
                requirement_id=document.requirement_id,
                name=document.name,
                notes=document.notes,
                is_required=document.is_required,
                validity_count=document.validity_count,
                validity_unit=document.validity_unit,
                needs_apostille=document.needs_apostille,
                needs_translation=document.needs_translation,
                needs_certified=document.needs_certified,
                is_passport=document.is_passport,
                sort_order=document.sort_order,
                created_from="renewal",
            )
            session.add(target)
            await session.flush()
        try:
            folder = await _folder(session, new, applicant)
            drive_id = await drive.copy(version.drive_file_id, version.file_name, folder)
        except DriveError:
            continue  # left as requested: upload it again
        target.status = document.status if document.status == "verified" else "verified"
        target.is_apostilled = document.is_apostilled
        target.is_translated = document.is_translated
        target.is_certified = document.is_certified
        target.original_seen = document.original_seen
        target.issued_on, target.expires_on = document.issued_on, document.expires_on
        target.verified_by_user_id, target.verified_at = (
            document.verified_by_user_id,
            document.verified_at,
        )
        target.status_reason = f"Copied from {old.file_number}"
        session.add(
            DocumentVersion(
                document_id=target.id,
                version=1,
                status="active",
                drive_folder_id=folder,
                drive_file_id=drive_id,
                file_name=version.file_name,
                mime_type=version.mime_type,
                size_bytes=version.size_bytes,
                md5=version.md5,
                uploaded_by_user_id=version.uploaded_by_user_id,
            )
        )
        count += 1
    await session.flush()
    return count


async def _folder(session: AsyncSession, file: ProcessingFile, applicant: Applicant | None) -> str:
    """The new file's Drive folder for a document (made in this transaction)."""
    drive = get_drive()
    if not file.drive_folder_id:
        parent = await processing_documents._programme_folder(session, file)  # noqa: SLF001
        file.drive_folder_id = await drive.create_folder(
            processing_documents._folder_name(f"{file.file_number} - {file.client_name}"),  # noqa: SLF001
            parent,
        )
    if applicant is None:
        return file.drive_folder_id
    if not applicant.drive_folder_id:
        applicant.drive_folder_id = await drive.create_folder(
            processing_documents._folder_name(applicant.full_name),  # noqa: SLF001
            file.drive_folder_id,
        )
    return applicant.drive_folder_id


# --- Processing › Renewals -------------------------------------------------------------------


async def renewals(
    session: AsyncSession,
    current: CurrentUser,
    *,
    days: int = 90,
    program_id: uuid.UUID | None = None,
    mine: bool = False,
) -> RenewalList:
    """Files whose applicants' visas or cards expire within ``days``, soonest first.

    Also those that expired in the last year; only files in the caller's scope.
    """
    today = _today()
    days = max(1, min(days, MAX_WINDOW))
    query = (
        select(Applicant, ProcessingFile)
        .join(ProcessingFile, ProcessingFile.id == Applicant.file_id)
        .where(
            ProcessingFile.status.not_in(NOT_RENEWABLE),
            Applicant.is_included.is_(True),
            Applicant.valid_until.is_not(None),
            Applicant.valid_until <= today + timedelta(days=days),
            Applicant.valid_until >= today - timedelta(days=MAX_WINDOW),
        )
        .order_by(Applicant.valid_until, Applicant.sort_order)
    )
    if program_id:
        query = query.where(ProcessingFile.program_id == program_id)
    if mine:
        me = current.user.id
        query = query.where(
            or_(
                ProcessingFile.case_manager_user_id == me,
                ProcessingFile.sales_owner_user_id == me,
            )
        )
    query = await _scoped(session, current, query)
    grouped: dict[uuid.UUID, tuple[ProcessingFile, list[Applicant]]] = {}
    for applicant, file in (await session.execute(query)).unique().all():
        grouped.setdefault(file.id, (file, []))[1].append(applicant)
    later: dict[uuid.UUID, ProcessingFile] = {}
    if grouped:
        for renewal in (
            await session.scalars(
                select(ProcessingFile)
                .where(
                    ProcessingFile.renewal_of_file_id.in_(list(grouped)),
                    ProcessingFile.status.not_in(NOT_RENEWABLE),
                )
                .order_by(ProcessingFile.opened_at)
            )
        ).unique():
            later.setdefault(renewal.renewal_of_file_id, renewal)  # type: ignore[arg-type]
    rows, counts = [], RenewalCounts()
    for file, applicants in grouped.values():
        first = applicants[0].valid_until
        assert first is not None  # noqa: S101 - filtered in the query
        left = (first - today).days
        renewal = later.get(file.id)
        if renewal is None:
            if left < 0:
                counts.expired += 1
            else:
                counts.within_30 += left <= 30
                counts.within_60 += left <= 60
                counts.within_90 += left <= 90
        rows.append(
            RenewalRow(
                file_id=file.id,
                file_number=file.file_number,
                client_name=file.client_name,
                programme=file.program.name,
                status=file.status,
                case_manager=file.case_manager.full_name if file.case_manager else None,
                sales_owner=file.sales_owner.full_name if file.sales_owner else None,
                valid_until=first,
                days_left=left,
                applicants=[
                    RenewalApplicant(
                        id=a.id,
                        full_name=a.full_name,
                        relationship=a.relationship_,
                        valid_until=a.valid_until,  # type: ignore[arg-type]
                    )
                    for a in applicants
                ],
                renewal_file=_link(renewal) if renewal else None,
            )
        )
    programmes = (
        await session.execute(
            select(Program.id, Program.name)
            .where(Program.organization_id == current.organization_id, Program.is_active)
            .order_by(Program.name)
        )
    ).all()
    return RenewalList(
        rows=rows,
        counts=counts,
        programmes=[ProgrammeOption(id=i, name=n) for i, n in programmes],
    )


# --- Company (Business Formation) ------------------------------------------------------------


async def _events(
    session: AsyncSession, entity_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CompanyEvent]]:
    out: dict[uuid.UUID, list[CompanyEvent]] = {}
    if not entity_ids:
        return out
    for event in (
        await session.scalars(
            select(ComplianceEvent)
            .where(ComplianceEvent.entity_id.in_(entity_ids), ComplianceEvent.status == "open")
            .order_by(ComplianceEvent.due_date)
        )
    ).unique():
        out.setdefault(event.entity_id, []).append(
            CompanyEvent(kind=event.kind, due_date=event.due_date)
        )
    return out


def _company(entity: BusinessEntity, events: list[CompanyEvent]) -> CompanyRef:
    return CompanyRef(
        id=entity.id,
        lead_id=entity.lead_id,
        company_name=entity.company_name,
        client_name=entity.client_name,
        jurisdiction_name=entity.jurisdiction_name,
        country=entity.country,
        renewal_date=entity.renewal_date,
        ct_filing_date=entity.ct_filing_date,
        vat_first_filing_date=entity.vat_first_filing_date,
        status=entity.status,
        open_events=events,
    )


async def company(session: AsyncSession, file: ProcessingFile) -> CompanyRef | None:
    """The company linked to the file, with its open compliance cycles."""
    if not file.business_entity_id:
        return None
    entity = await session.get(BusinessEntity, file.business_entity_id)
    if entity is None or entity.deleted_at is not None:
        return None
    return _company(entity, (await _events(session, [entity.id])).get(entity.id, []))


async def company_options(
    session: AsyncSession, current: CurrentUser, file_id: uuid.UUID, search: str | None
) -> CompanyOptions:
    """The client's companies first, then (with a search) other companies by name."""
    file = await get_file(session, current, file_id)
    query = select(BusinessEntity).where(
        BusinessEntity.organization_id == current.organization_id,
        BusinessEntity.deleted_at.is_(None),
    )
    text = (search or "").strip()
    if text:
        like = f"%{text}%"
        query = query.where(
            or_(
                BusinessEntity.company_name.ilike(like),
                BusinessEntity.client_name.ilike(like),
            )
        )
    elif file.lead_id:
        query = query.where(BusinessEntity.lead_id == file.lead_id)
    else:
        return CompanyOptions(items=[])
    entities = list(
        (await session.scalars(query.order_by(BusinessEntity.company_name).limit(20))).unique()
    )
    entities.sort(key=lambda e: (e.lead_id != file.lead_id, e.company_name.lower()))
    events = await _events(session, [e.id for e in entities])
    return CompanyOptions(items=[_company(e, events.get(e.id, [])) for e in entities])


async def link_company(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    entity_id: uuid.UUID | None,
) -> FileDetail:
    """Link the file to a company (or unlink it)."""
    _require_edit(current)
    file = await get_file(session, current, file_id)
    before = await company(session, file)
    entity = None
    if entity_id is not None:
        entity = await session.get(BusinessEntity, entity_id)
        if (
            entity is None
            or entity.organization_id != current.organization_id
            or entity.deleted_at is not None
        ):
            raise not_found("Company")
    if (before.id if before else None) == entity_id:
        return await detail(session, current, file.id)
    file.business_entity_id = entity_id
    meta = {
        "from": before.company_name if before else None,
        "to": entity.company_name if entity else None,
    }
    session.add(_activity(file, current, "company_linked", meta=meta))
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="company_linked",
        changes={"company": [meta["from"], meta["to"]]},
        request=request,
    )
    await session.commit()
    return await detail(session, current, file.id)


async def visa_files(
    session: AsyncSession, entity_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[LinkedVisaFile]]:
    """Processing files linked to each company, with their valid-until dates."""
    out: dict[uuid.UUID, list[LinkedVisaFile]] = {}
    if not entity_ids:
        return out
    files = list(
        (
            await session.scalars(
                select(ProcessingFile)
                .where(ProcessingFile.business_entity_id.in_(entity_ids))
                .order_by(ProcessingFile.opened_at.desc())
            )
        ).unique()
    )
    applicants: dict[uuid.UUID, list[Applicant]] = {}
    if files:
        for a in (
            await session.scalars(
                select(Applicant)
                .where(
                    Applicant.file_id.in_([f.id for f in files]),
                    Applicant.is_included.is_(True),
                    Applicant.valid_until.is_not(None),
                )
                .order_by(Applicant.valid_until)
            )
        ).all():
            applicants.setdefault(a.file_id, []).append(a)
    for f in files:
        out.setdefault(f.business_entity_id, []).append(  # type: ignore[arg-type]
            LinkedVisaFile(
                id=f.id,
                file_number=f.file_number,
                programme=f.program.name,
                status=f.status,
                applicants=[
                    RenewalApplicant(
                        id=a.id,
                        full_name=a.full_name,
                        relationship=a.relationship_,
                        valid_until=a.valid_until,  # type: ignore[arg-type]
                    )
                    for a in applicants.get(f.id, [])
                ],
            )
        )
    return out
