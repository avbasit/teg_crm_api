"""Processing P6: KYC/AML records per applicant, the compliance gate, compliance pack, consent.

Decided 21 Dec 2026:
- One Compliance Officer for all offices approves records (``processing.kyc`` A).
- High-risk records also need a Super Admin (the spec's "Director", D1); a Super Admin who
  approves a high-risk record gives both approvals at once.
- PEP, sanctions and adverse media are checked outside the CRM; each is recorded as clear, a
  match, or skipped with a reason. Evidence (screenshots, reports) can be uploaded.
- A file can't go to Submitted until every included applicant aged 18 or over (or with no date
  of birth) has an approved record (PR-K2). Editing an approved record sends it back to open.
- Consent (PR-DP2) is recorded on the client's contact against a published consent form
  version. It is shown as a warning, not a gate.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import PurePath
from typing import Any

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import forbidden, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.models.identity import Role, RoleMenuPermission, User
from app.models.leads import Contact
from app.models.processing import (
    Applicant,
    ConsentForm,
    DocumentVersion,
    FileActivity,
    FileDocument,
    KycEvidence,
    KycRecord,
    ProcessingFile,
)
from app.repositories.audit_repository import add_audit_log, log_document_view
from app.schemas.processing import ConsentOut, KycSummary
from app.schemas.processing_documents import DocumentUploadStart
from app.schemas.processing_kyc import (
    CompliancePack,
    ConsentFormIn,
    ConsentFormOut,
    ConsentForms,
    ConsentIn,
    FileKyc,
    KycAllowed,
    KycApplicant,
    KycEvidenceOut,
    KycHold,
    KycIn,
    KycQueue,
    KycQueueItem,
    KycRecordOut,
    PackItem,
)
from app.schemas.users import UserRef
from app.services import kyc_pdf, partner_email, partner_service, processing_documents
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_service import (
    CLOSED,
    HEAD_OFFICE_TZ,
    STATUS_LABEL,
    _activity,
    _open_file,
    _scoped,
    get_file,
    not_archived,
)
from app.services.processing_service import MENU as FILES

MENU = "processing.kyc"
CONSENT_MENU = "settings.consent"
ADULT_AGE = 18
CHECKS = (
    ("pep", "PEP check"),
    ("sanctions", "Sanctions screening"),
    ("adverse_media", "Adverse media"),
)
FIELDS = (
    "pep",
    "pep_notes",
    "sanctions",
    "sanctions_notes",
    "adverse_media",
    "adverse_media_notes",
    "screened_with",
    "source_of_funds",
    "source_of_wealth",
    "risk_rating",
    "risk_notes",
    "checked_by_user_id",
    "checked_on",
)
WAITING = ("review", "director")
METHOD_LABEL = {
    "signed_form": "Signed form",
    "email": "By email",
    "portal": "Online",
    "other": "Other",
}


# --- Rights ----------------------------------------------------------------------------------


def can_view(current: CurrentUser) -> bool:
    """See KYC records."""
    return current.can(MENU, "view")


def can_edit(current: CurrentUser) -> bool:
    """Record checks, upload evidence, send for approval, hold and release files."""
    return current.can(MENU, "edit")


def can_approve(current: CurrentUser) -> bool:
    """Approve or return records (the Compliance Officer)."""
    return current.can(MENU, "assign")


def can_director(current: CurrentUser) -> bool:
    """Approve high-risk records (Super Admin)."""
    return current.is_super_admin


def can_export(current: CurrentUser) -> bool:
    """Download a compliance pack."""
    return current.can(MENU, "export")


def _require(allowed: bool, message: str) -> None:
    if not allowed:
        raise forbidden(message)


# --- Rules -----------------------------------------------------------------------------------


def today() -> date:
    """Today at head office."""
    return now_utc().astimezone(HEAD_OFFICE_TZ).date()


def is_adult(born: date | None, on: date) -> bool:
    """18 or over on ``on``; someone with no date of birth counts as an adult."""
    if born is None:
        return True
    years = on.year - born.year - ((on.month, on.day) < (born.month, born.day))
    return years >= ADULT_AGE


def needs_kyc(applicant: Applicant, on: date) -> bool:
    """Included on the file and an adult."""
    return applicant.is_included and is_adult(applicant.date_of_birth, on)


def state_of(record: KycRecord | None) -> str:
    """``missing`` or the record's status."""
    return record.status if record else "missing"


def missing_of(record: KycRecord) -> list[str]:
    """What must be filled in before the record goes for approval."""
    missing = []
    for key, label in CHECKS:
        result, notes = getattr(record, key), getattr(record, f"{key}_notes")
        if result is None:
            missing.append(f"{label} result")
        elif result == "skipped" and not notes:
            missing.append(f"Why the {label.lower()} was skipped")
        elif result == "match" and not notes:
            missing.append(f"Notes on the {label.lower()} match")
    if not record.source_of_funds:
        missing.append("Source of funds")
    if not record.source_of_wealth:
        missing.append("Source of wealth")
    if record.risk_rating is None:
        missing.append("Risk rating")
    if record.checked_by_user_id is None:
        missing.append("Who checked")
    if record.checked_on is None:
        missing.append("Date checked")
    return missing


def skipped_of(record: KycRecord) -> list[str]:
    """Checks marked skipped."""
    return [label for key, label in CHECKS if getattr(record, key) == "skipped"]


def blocker_text(applicant: Applicant, record: KycRecord | None) -> str | None:
    """Why this applicant stops the file going to Submitted (None if they don't)."""
    state = state_of(record)
    name = applicant.full_name
    if state == "approved":
        return None
    if state == "missing":
        return f"{name}: KYC not started"
    if state in ("open", "returned"):
        return f"{name}: KYC not sent for approval"
    if state == "review":
        return f"{name}: KYC waiting for the Compliance Officer"
    return f"{name}: high risk, waiting for a Super Admin"


def blockers_of(
    applicants: Iterable[Applicant], records: dict[uuid.UUID, KycRecord], on: date
) -> list[str]:
    """What stops the file going to Submitted."""
    texts = []
    for applicant in applicants:
        if needs_kyc(applicant, on):
            text = blocker_text(applicant, records.get(applicant.id))
            if text:
                texts.append(text)
    return texts


# --- Loading ---------------------------------------------------------------------------------


async def _applicants(session: AsyncSession, file_id: uuid.UUID) -> list[Applicant]:
    return list(
        (
            await session.scalars(
                select(Applicant)
                .where(Applicant.file_id == file_id)
                .order_by(Applicant.sort_order, Applicant.created_at)
            )
        ).all()
    )


async def _records(session: AsyncSession, file_id: uuid.UUID) -> dict[uuid.UUID, KycRecord]:
    rows = await session.scalars(
        select(KycRecord)
        .where(KycRecord.file_id == file_id)
        .execution_options(populate_existing=True)
    )
    return {r.applicant_id: r for r in rows}


async def _users(session: AsyncSession, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, User]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    return {u.id: u for u in (await session.scalars(select(User).where(User.id.in_(wanted))))}


def _ref(users: dict[uuid.UUID, User], user_id: uuid.UUID | None) -> UserRef | None:
    user = users.get(user_id) if user_id else None
    return UserRef.model_validate(user) if user else None


async def gate(session: AsyncSession, file: ProcessingFile) -> list[str]:
    """What stops ``file`` going to Submitted (PR-K2)."""
    return blockers_of(
        await _applicants(session, file.id), await _records(session, file.id), today()
    )


async def latest_form_version(session: AsyncSession, organization_id: uuid.UUID) -> int | None:
    """The newest published consent form version."""
    return await session.scalar(
        select(func.max(ConsentForm.version)).where(
            ConsentForm.organization_id == organization_id,
            ConsentForm.published_at.is_not(None),
        )
    )


async def consent_of(session: AsyncSession, file: ProcessingFile) -> ConsentOut | None:
    """The client's recorded consent."""
    contact = await session.get(Contact, file.contact_id) if file.contact_id else None
    if contact is None or contact.consent_on is None:
        return None
    users = await _users(session, [contact.consent_by_user_id])
    return ConsentOut(
        on=contact.consent_on,
        version=int(contact.consent_version or 0),
        method=contact.consent_method,  # type: ignore[arg-type]
        notes=contact.consent_notes,
        recorded_by=_ref(users, contact.consent_by_user_id),
        recorded_at=contact.consent_recorded_at,
    )


async def summary(
    session: AsyncSession, file: ProcessingFile, applicants: list[Applicant]
) -> KycSummary:
    """KYC counts for File 360 (everyone who can open the file sees them)."""
    on = today()
    records = await _records(session, file.id)
    required = [a for a in applicants if needs_kyc(a, on)]
    states = [state_of(records.get(a.id)) for a in required]
    return KycSummary(
        required=len(required),
        approved=states.count("approved"),
        waiting=sum(1 for s in states if s in WAITING),
        blockers=blockers_of(applicants, records, on),
        consent=await consent_of(session, file),
        consent_form_version=await latest_form_version(session, file.organization_id),
    )


async def _evidence(
    session: AsyncSession, record_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[KycEvidence]]:
    found: dict[uuid.UUID, list[KycEvidence]] = {}
    if not record_ids:
        return found
    rows = await session.scalars(
        select(KycEvidence)
        .where(
            KycEvidence.record_id.in_(record_ids),
            KycEvidence.status == "active",
            KycEvidence.deleted_at.is_(None),
        )
        .order_by(KycEvidence.uploaded_at)
    )
    for row in rows:
        found.setdefault(row.record_id, []).append(row)
    return found


def _record_out(
    record: KycRecord, users: dict[uuid.UUID, User], evidence: list[KycEvidence]
) -> KycRecordOut:
    return KycRecordOut(
        id=record.id,
        pep=record.pep,  # type: ignore[arg-type]
        pep_notes=record.pep_notes,
        sanctions=record.sanctions,  # type: ignore[arg-type]
        sanctions_notes=record.sanctions_notes,
        adverse_media=record.adverse_media,  # type: ignore[arg-type]
        adverse_media_notes=record.adverse_media_notes,
        screened_with=record.screened_with,
        source_of_funds=record.source_of_funds,
        source_of_wealth=record.source_of_wealth,
        risk_rating=record.risk_rating,  # type: ignore[arg-type]
        risk_notes=record.risk_notes,
        checked_by=_ref(users, record.checked_by_user_id),
        checked_on=record.checked_on,
        status=record.status,  # type: ignore[arg-type]
        submitted_by=_ref(users, record.submitted_by_user_id),
        submitted_at=record.submitted_at,
        approved_by=_ref(users, record.approved_by_user_id),
        approved_at=record.approved_at,
        director_by=_ref(users, record.director_by_user_id),
        director_at=record.director_at,
        returned_reason=record.returned_reason,
        returned_by=_ref(users, record.returned_by_user_id),
        returned_at=record.returned_at,
        evidence=[
            KycEvidenceOut(
                id=e.id,
                file_name=e.file_name,
                mime_type=e.mime_type,
                size_bytes=int(e.size_bytes),
                uploaded_by=UserRef.model_validate(e.uploaded_by) if e.uploaded_by else None,
                uploaded_at=e.uploaded_at,
            )
            for e in evidence
        ],
        missing=missing_of(record),
        skipped=skipped_of(record),
        updated_at=record.updated_at,
    )


def _user_ids(record: KycRecord) -> list[uuid.UUID | None]:
    return [
        record.checked_by_user_id,
        record.submitted_by_user_id,
        record.approved_by_user_id,
        record.director_by_user_id,
        record.returned_by_user_id,
    ]


async def _role_holders(
    session: AsyncSession, organization_id: uuid.UUID, condition: Any
) -> list[User]:
    """Active staff whose role (or second role) has a ``processing.kyc`` right."""
    roles = select(RoleMenuPermission.role_id).where(RoleMenuPermission.menu_key == MENU, condition)
    return list(
        (
            await session.scalars(
                select(User)
                .where(
                    User.organization_id == organization_id,
                    User.status == "active",
                    User.archived_at.is_(None),
                    or_(User.role_id.in_(roles), User.second_role_id.in_(roles)),
                )
                .order_by(User.full_name)
            )
        ).unique()
    )


async def _super_admins(session: AsyncSession, organization_id: uuid.UUID) -> list[User]:
    return list(
        (
            await session.scalars(
                select(User)
                .join(Role, Role.id == User.role_id)
                .where(
                    User.organization_id == organization_id,
                    User.status == "active",
                    User.archived_at.is_(None),
                    Role.key == "super_admin",
                )
            )
        ).unique()
    )


async def file_kyc(session: AsyncSession, current: CurrentUser, file_id: uuid.UUID) -> FileKyc:
    """The KYC tab."""
    _require(can_view(current), "You can't see KYC records.")
    file = await get_file(session, current, file_id)
    return await _file_kyc(session, current, file)


async def _file_kyc(session: AsyncSession, current: CurrentUser, file: ProcessingFile) -> FileKyc:
    on = today()
    applicants = await _applicants(session, file.id)
    records = await _records(session, file.id)
    evidence = await _evidence(session, [r.id for r in records.values()])
    users = await _users(session, [i for r in records.values() for i in _user_ids(r)])
    staff = await _role_holders(session, current.organization_id, RoleMenuPermission.can_edit)
    is_open = file.status not in CLOSED
    return FileKyc(
        file_id=file.id,
        file_status=file.status,  # type: ignore[arg-type]
        applicants=[
            KycApplicant(
                applicant_id=a.id,
                full_name=a.full_name,
                relationship=a.relationship_,  # type: ignore[arg-type]
                date_of_birth=a.date_of_birth,
                is_included=a.is_included,
                adult=is_adult(a.date_of_birth, on),
                required=needs_kyc(a, on),
                state=state_of(records.get(a.id)),  # type: ignore[arg-type]
                record=_record_out(records[a.id], users, evidence.get(records[a.id].id, []))
                if a.id in records
                else None,
            )
            for a in applicants
        ],
        blockers=blockers_of(applicants, records, on),
        consent=await consent_of(session, file),
        consent_form_version=await latest_form_version(session, file.organization_id),
        staff=[UserRef.model_validate(u) for u in staff],
        allowed=KycAllowed(
            edit=can_edit(current) and is_open,
            approve=can_approve(current) and is_open,
            director=can_director(current) and is_open,
            export=can_export(current),
            hold=can_edit(current) and is_open,
        ),
    )


# --- Changes ---------------------------------------------------------------------------------


def _audit(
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


async def _record(
    session: AsyncSession, current: CurrentUser, record_id: uuid.UUID
) -> tuple[KycRecord, ProcessingFile, Applicant]:
    record = await session.get(KycRecord, record_id, populate_existing=True)
    if record is None or record.organization_id != current.organization_id:
        raise not_found("KYC record")
    file = await get_file(session, current, record.file_id)
    applicant = await session.get(Applicant, record.applicant_id)
    if applicant is None:
        raise not_found("Applicant")
    return record, file, applicant


def _clear_approvals(record: KycRecord) -> None:
    record.submitted_by_user_id, record.submitted_at = None, None
    record.approved_by_user_id, record.approved_at = None, None
    record.director_by_user_id, record.director_at = None, None


async def save(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    applicant_id: uuid.UUID,
    body: KycIn,
) -> FileKyc:
    """Start or change an applicant's record (a sent or approved record goes back to open)."""
    _require(can_edit(current), "You can view KYC records but not change them.")
    file = await get_file(session, current, file_id)
    _open_file(file)
    applicant = await session.get(Applicant, applicant_id)
    if applicant is None or applicant.file_id != file.id:
        raise invalid("unknown_applicant", "That applicant isn't on this file.")
    if body.checked_by_user_id is not None:
        checker = await session.get(User, body.checked_by_user_id)
        if checker is None or checker.organization_id != current.organization_id:
            raise invalid("unknown_user", "Choose who checked from the list.")
    if body.checked_on is not None and body.checked_on > today():
        raise invalid("future_date", "The date checked can't be in the future.")
    record = await session.scalar(
        select(KycRecord)
        .where(KycRecord.applicant_id == applicant.id)
        .execution_options(populate_existing=True)
    )
    created = record is None
    if record is None:
        record = KycRecord(
            organization_id=current.organization_id,
            file_id=file.id,
            applicant_id=applicant.id,
            status="open",
        )
        session.add(record)
    values = body.model_dump()
    changed = [f for f in FIELDS if getattr(record, f) != values[f]]
    if not changed and not created:
        return await _file_kyc(session, current, file)
    for name in changed:
        setattr(record, name, values[name])
    reopened = record.status in ("review", "director", "approved")
    if reopened:
        before = record.status
        record.status = "open"
        _clear_approvals(record)
        session.add(
            _activity(
                file,
                current,
                "kyc_reopened",
                meta={"applicant": applicant.full_name, "from": before},
            )
        )
    _audit(
        session,
        request,
        current,
        file,
        "kyc_reopened" if reopened else "kyc_saved",
        {"applicant": applicant.full_name, "fields": changed},
    )
    await session.commit()
    return await _file_kyc(session, current, file)


async def submit(
    session: AsyncSession, request: Request, current: CurrentUser, record_id: uuid.UUID
) -> FileKyc:
    """Send a complete record to the Compliance Officer."""
    _require(can_edit(current), "You can view KYC records but not change them.")
    record, file, applicant = await _record(session, current, record_id)
    _open_file(file)
    if record.status not in ("open", "returned"):
        raise invalid("kyc_state", "This record has already been sent for approval.")
    missing = missing_of(record)
    if missing:
        raise invalid("kyc_incomplete", "Fill in first: " + ", ".join(missing) + ".")
    now = now_utc()
    record.status = "review"
    record.submitted_by_user_id, record.submitted_at = current.user.id, now
    record.returned_reason, record.returned_by_user_id, record.returned_at = None, None, None
    approvers = await _role_holders(session, current.organization_id, RoleMenuPermission.can_assign)
    session.add(
        _activity(
            file,
            current,
            "kyc_submitted",
            meta={"applicant": applicant.full_name, "risk": record.risk_rating},
            at=now,
            notified=[u.id for u in approvers if u.id != current.user.id],
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "kyc_submitted",
        {"applicant": applicant.full_name, "risk": record.risk_rating},
    )
    await session.commit()
    return await _file_kyc(session, current, file)


async def approve(
    session: AsyncSession, request: Request, current: CurrentUser, record_id: uuid.UUID
) -> FileKyc:
    """Approve a record: the Compliance Officer, then a Super Admin for high risk."""
    record, file, applicant = await _record(session, current, record_id)
    _open_file(file)
    now = now_utc()
    name = applicant.full_name
    if record.status == "review":
        _require(can_approve(current), "Only the Compliance Officer approves KYC records.")
        record.approved_by_user_id, record.approved_at = current.user.id, now
        if record.risk_rating == "high" and not can_director(current):
            record.status = "director"
            admins = await _super_admins(session, current.organization_id)
            session.add(
                _activity(
                    file,
                    current,
                    "kyc_director",
                    meta={"applicant": name},
                    at=now,
                    notified=[u.id for u in admins if u.id != current.user.id],
                )
            )
            _audit(session, request, current, file, "kyc_approved", {"applicant": name})
        else:
            if record.risk_rating == "high":
                record.director_by_user_id, record.director_at = current.user.id, now
            record.status = "approved"
            session.add(
                _activity(
                    file,
                    current,
                    "kyc_approved",
                    meta={"applicant": name, "risk": record.risk_rating},
                    at=now,
                )
            )
            _audit(
                session,
                request,
                current,
                file,
                "kyc_approved",
                {"applicant": name, "risk": record.risk_rating},
            )
    elif record.status == "director":
        _require(can_director(current), "Only a Super Admin approves high-risk applicants.")
        record.director_by_user_id, record.director_at = current.user.id, now
        record.status = "approved"
        session.add(
            _activity(
                file,
                current,
                "kyc_approved",
                meta={"applicant": name, "risk": "high", "director": True},
                at=now,
            )
        )
        _audit(session, request, current, file, "kyc_director_approved", {"applicant": name})
    else:
        raise invalid("kyc_state", "This record isn't waiting for approval.")
    await session.commit()
    return await _file_kyc(session, current, file)


async def return_record(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    record_id: uuid.UUID,
    reason: str,
) -> FileKyc:
    """Send a record back to the checker with a reason."""
    record, file, applicant = await _record(session, current, record_id)
    _open_file(file)
    if record.status == "review":
        _require(can_approve(current), "Only the Compliance Officer returns KYC records.")
    elif record.status == "director":
        _require(can_director(current), "Only a Super Admin returns high-risk applicants.")
    else:
        raise invalid("kyc_state", "This record isn't waiting for approval.")
    now = now_utc()
    before = record.status
    notify = {record.submitted_by_user_id, record.checked_by_user_id} - {None, current.user.id}
    record.status = "returned"
    record.returned_reason, record.returned_by_user_id, record.returned_at = (
        reason,
        current.user.id,
        now,
    )
    _clear_approvals(record)
    session.add(
        _activity(
            file,
            current,
            "kyc_returned",
            body=reason,
            meta={"applicant": applicant.full_name, "from": before},
            at=now,
            notified=[i for i in notify if i],
        )
    )
    _audit(
        session,
        request,
        current,
        file,
        "kyc_returned",
        {"applicant": applicant.full_name, "reason": reason},
    )
    await session.commit()
    return await _file_kyc(session, current, file)


# --- Evidence uploads ------------------------------------------------------------------------


async def _evidence_folder(
    session: AsyncSession, record: KycRecord, file: ProcessingFile, applicant: Applicant
) -> str:
    """The applicant's "KYC" folder in Drive (made on the first upload)."""
    await session.execute(select(KycRecord.id).where(KycRecord.id == record.id).with_for_update())
    await session.refresh(record, ["drive_folder_id"])
    if record.drive_folder_id:
        return record.drive_folder_id
    parent = await processing_documents._folder_for(session, file, applicant)  # noqa: SLF001
    record.drive_folder_id = await get_drive().create_folder("KYC", parent)
    await session.commit()
    return record.drive_folder_id


async def start_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    record_id: uuid.UUID,
    body: DocumentUploadStart,
) -> tuple[uuid.UUID, str]:
    """Open a Drive upload for a piece of evidence; returns (evidence id, URL)."""
    _require(can_edit(current), "You can view KYC records but not change them.")
    record, file, applicant = await _record(session, current, record_id)
    _open_file(file)
    mime = processing_documents.accepted_type(body.file_name, body.mime_type)
    if mime is None:
        raise invalid("file_type", "Upload a PDF, JPG, PNG or iPhone photo (HEIC).")
    limit = processing_documents.MAX_UPLOAD_MB
    if body.size_bytes > limit * 1024 * 1024:
        raise invalid("file_size", f"Files can be up to {limit} MB.")
    suffix = PurePath(body.file_name).suffix.lower() or ".pdf"
    name = (body.file_name.strip() or f"KYC evidence{suffix}")[:255]
    try:
        folder = await _evidence_folder(session, record, file, applicant)
        origin = request.headers.get("origin") or partner_email.web_link("")
        url = await get_drive().start_upload(name, mime, body.size_bytes, folder, origin)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    evidence = KycEvidence(
        record_id=record.id,
        status="pending",
        drive_folder_id=folder,
        file_name=name,
        mime_type=mime,
        size_bytes=body.size_bytes,
        uploaded_by_user_id=current.user.id,
    )
    session.add(evidence)
    await session.commit()
    return evidence.id, url


async def _evidence_row(
    session: AsyncSession, current: CurrentUser, evidence_id: uuid.UUID
) -> tuple[KycEvidence, KycRecord, ProcessingFile, Applicant]:
    evidence = await session.get(KycEvidence, evidence_id, populate_existing=True)
    if evidence is None or evidence.deleted_at is not None:
        raise not_found("Evidence")
    record, file, applicant = await _record(session, current, evidence.record_id)
    return evidence, record, file, applicant


async def complete_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    evidence_id: uuid.UUID,
    drive_file_id: str,
) -> FileKyc:
    """Check what Drive received (right folder, right size), then keep it."""
    _require(can_edit(current), "You can view KYC records but not change them.")
    evidence, _record_row, file, applicant = await _evidence_row(session, current, evidence_id)
    if evidence.status != "pending":
        raise not_found("Upload")
    try:
        stored = await get_drive().get_file(drive_file_id)
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if evidence.drive_folder_id not in stored.parents or stored.size != evidence.size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    evidence.status, evidence.drive_file_id, evidence.md5 = "active", drive_file_id, stored.md5
    evidence.uploaded_at = now_utc()
    _audit(
        session,
        request,
        current,
        file,
        "kyc_evidence_uploaded",
        {"applicant": applicant.full_name, "file_name": evidence.file_name},
    )
    await session.commit()
    return await _file_kyc(session, current, file)


async def remove_evidence(
    session: AsyncSession, request: Request, current: CurrentUser, evidence_id: uuid.UUID
) -> FileKyc:
    """Take a piece of evidence off the record (the file stays in Google Drive)."""
    _require(can_edit(current), "You can view KYC records but not change them.")
    evidence, _record_row, file, applicant = await _evidence_row(session, current, evidence_id)
    _open_file(file)
    evidence.deleted_at = now_utc()
    _audit(
        session,
        request,
        current,
        file,
        "kyc_evidence_removed",
        {"applicant": applicant.full_name, "file_name": evidence.file_name},
    )
    await session.commit()
    return await _file_kyc(session, current, file)


async def download(
    session: AsyncSession,
    current: CurrentUser,
    evidence_id: uuid.UUID,
    part: int,
    request: Request | None = None,
) -> processing_documents.Part:
    """A part of an evidence file (header ``X-Parts`` says how many there are)."""
    _require(can_view(current), "You can't see KYC records.")
    evidence, _record, file, applicant = await _evidence_row(session, current, evidence_id)
    not_archived(file)
    if evidence.status != "active" or not evidence.drive_file_id:
        raise not_found("Evidence")
    size = int(evidence.size_bytes)
    chunk = processing_documents.PART_BYTES
    parts = max(1, -(-size // chunk))
    if part < 0 or part >= parts:
        raise invalid("invalid_part", "That part of the file doesn't exist.")
    start = part * chunk
    end = min(size, start + chunk) - 1
    try:
        content = await get_drive().download_range(evidence.drive_file_id, start, end)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    if part == 0:
        await log_document_view(
            session,
            request,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            file_id=file.id,
            details={
                "kind": "kyc_evidence",
                "document": "KYC evidence",
                "applicant": applicant.full_name,
                "file_name": evidence.file_name,
            },
        )
    return processing_documents.Part(evidence.file_name, evidence.mime_type, content, parts)


# --- Compliance page -------------------------------------------------------------------------


async def queue(session: AsyncSession, current: CurrentUser) -> KycQueue:
    """Applicants on open files whose KYC isn't approved, and files on compliance hold."""
    _require(can_view(current), "You can't see KYC records.")
    files = (
        await session.scalars(
            await _scoped(
                session,
                current,
                select(ProcessingFile).where(ProcessingFile.status.not_in(CLOSED)),
            )
        )
    ).all()
    by_id = {f.id: f for f in files}
    if not by_id:
        return KycQueue(items=[], holds=[])
    applicants = (
        await session.scalars(
            select(Applicant)
            .where(Applicant.file_id.in_(by_id))
            .order_by(Applicant.sort_order, Applicant.created_at)
        )
    ).all()
    records = {
        r.applicant_id: r
        for r in await session.scalars(select(KycRecord).where(KycRecord.file_id.in_(by_id)))
    }
    users = await _users(
        session,
        [i for r in records.values() for i in _user_ids(r)]
        + [f.case_manager_user_id for f in files],
    )
    on = today()
    items = []
    for applicant in applicants:
        record = records.get(applicant.id)
        if not needs_kyc(applicant, on) or state_of(record) == "approved":
            continue
        file = by_id[applicant.file_id]
        items.append(
            KycQueueItem(
                file_id=file.id,
                file_number=file.file_number,
                client_name=file.client_name,
                program_name=file.program.name,
                file_status=file.status,  # type: ignore[arg-type]
                case_manager=_ref(users, file.case_manager_user_id),
                applicant_id=applicant.id,
                applicant_name=applicant.full_name,
                relationship=applicant.relationship_,  # type: ignore[arg-type]
                state=state_of(record),  # type: ignore[arg-type]
                risk_rating=record.risk_rating if record else None,  # type: ignore[arg-type]
                checked_by=_ref(users, record.checked_by_user_id) if record else None,
                submitted_at=record.submitted_at if record else None,
                updated_at=record.updated_at if record else None,
            )
        )
    held = [f for f in files if f.status == "on_hold_compliance"]
    since: dict[uuid.UUID, tuple[datetime, str | None]] = {}
    if held:
        rows = await session.execute(
            select(FileActivity.file_id, FileActivity.occurred_at, FileActivity.body)
            .where(
                FileActivity.file_id.in_([f.id for f in held]),
                FileActivity.type == "status_changed",
                FileActivity.meta["to"].astext == "on_hold_compliance",
            )
            .order_by(FileActivity.occurred_at)
        )
        for file_id, at, body in rows.all():
            since[file_id] = (at, body)
    holds = [
        KycHold(
            file_id=f.id,
            file_number=f.file_number,
            client_name=f.client_name,
            program_name=f.program.name,
            since=since.get(f.id, (None, None))[0],
            reason=since.get(f.id, (None, None))[1],
        )
        for f in held
    ]
    return KycQueue(items=items, holds=holds)


# --- Compliance pack -------------------------------------------------------------------------


def _safe(text: str) -> str:
    """A name that is safe as a folder or file name in a zip."""
    cleaned = "".join("_" if c in '\\/:*?"<>|' else c for c in text).strip(" .")
    return cleaned[:120] or "file"


@dataclass
class _PackDocument:
    owner: str
    name: str
    status: str
    version: DocumentVersion | None
    verified_by: str | None
    verified_at: datetime | None


async def _pack_documents(session: AsyncSession, file: ProcessingFile) -> list[_PackDocument]:
    names = {a.id: a.full_name for a in await _applicants(session, file.id)}
    documents = (
        await session.scalars(
            select(FileDocument)
            .where(FileDocument.file_id == file.id, FileDocument.deleted_at.is_(None))
            .order_by(FileDocument.applicant_id.nulls_first(), FileDocument.sort_order)
        )
    ).all()
    latest: dict[uuid.UUID, DocumentVersion] = {}
    if documents:
        for version in await session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id.in_([d.id for d in documents]),
                DocumentVersion.status == "active",
            )
            .order_by(DocumentVersion.version)
        ):
            latest[version.document_id] = version
    return [
        _PackDocument(
            owner=names.get(d.applicant_id, "File") if d.applicant_id else "File",
            name=d.name,
            status=d.status,
            version=latest.get(d.id),
            verified_by=d.verified_by.full_name if d.verified_by else None,
            verified_at=d.verified_at,
        )
        for d in documents
    ]


def _unique(path: str, used: set[str]) -> str:
    stem, dot, suffix = path.rpartition(".")
    candidate, n = path, 2
    while candidate.lower() in used:
        candidate = f"{stem} ({n}).{suffix}" if dot else f"{path} ({n})"
        n += 1
    used.add(candidate.lower())
    return candidate


async def pack(
    session: AsyncSession, request: Request, current: CurrentUser, file_id: uuid.UUID
) -> CompliancePack:
    """What goes into the file's compliance pack (PR-K4); the browser builds the zip."""
    _require(can_export(current), "You can't export compliance packs.")
    file = await get_file(session, current, file_id)
    not_archived(file)
    prefix = get_settings().api_prefix
    names = {a.id: a.full_name for a in await _applicants(session, file.id)}
    records = await _records(session, file.id)
    evidence = await _evidence(session, [r.id for r in records.values()])
    used: set[str] = {"00 index.pdf"}
    items = []
    for record in records.values():
        owner = _safe(names.get(record.applicant_id, "Applicant"))
        for e in evidence.get(record.id, []):
            items.append(
                PackItem(
                    path=_unique(f"KYC evidence/{owner}/{_safe(e.file_name)}", used),
                    url=f"{prefix}/processing/kyc-evidence/{e.id}/file",
                    mime_type=e.mime_type,
                    size_bytes=int(e.size_bytes),
                )
            )
    for doc in await _pack_documents(session, file):
        if doc.version is None:
            continue
        suffix = PurePath(doc.version.file_name).suffix.lower()
        name = _safe(f"{doc.name} v{doc.version.version}") + suffix
        items.append(
            PackItem(
                path=_unique(f"Documents/{_safe(doc.owner)}/{name}", used),
                url=f"{prefix}/processing/document-versions/{doc.version.id}/file",
                mime_type=doc.version.mime_type,
                size_bytes=int(doc.version.size_bytes),
            )
        )
    _audit(
        session,
        request,
        current,
        file,
        "compliance_pack_exported",
        {"files": len(items)},
    )
    await session.commit()
    return CompliancePack(
        zip_name=f"{_safe(file.file_number)} compliance pack.zip",
        index_url=f"{prefix}/processing/files/{file.id}/compliance-pack/index.pdf",
        items=items,
    )


async def pack_index(session: AsyncSession, current: CurrentUser, file_id: uuid.UUID) -> bytes:
    """The index PDF of the compliance pack."""
    _require(can_export(current), "You can't export compliance packs.")
    file = await get_file(session, current, file_id)
    applicants = await _applicants(session, file.id)
    records = await _records(session, file.id)
    evidence = await _evidence(session, [r.id for r in records.values()])
    users = await _users(
        session,
        [i for r in records.values() for i in _user_ids(r)] + [file.case_manager_user_id],
    )
    on = today()

    def name(user_id: uuid.UUID | None) -> str | None:
        user = users.get(user_id) if user_id else None
        return user.full_name if user else None

    people = []
    for a in applicants:
        record = records.get(a.id)
        people.append(
            kyc_pdf.PackPerson(
                name=a.full_name,
                relationship=a.relationship_,
                born=a.date_of_birth,
                nationality=a.nationality,
                included=a.is_included,
                required=needs_kyc(a, on),
                state=state_of(record),
                record=None
                if record is None
                else kyc_pdf.PackRecord(
                    checks=[
                        (label, getattr(record, key), getattr(record, f"{key}_notes"))
                        for key, label in CHECKS
                    ],
                    screened_with=record.screened_with,
                    source_of_funds=record.source_of_funds,
                    source_of_wealth=record.source_of_wealth,
                    risk=record.risk_rating,
                    risk_notes=record.risk_notes,
                    checked_by=name(record.checked_by_user_id),
                    checked_on=record.checked_on,
                    approved_by=name(record.approved_by_user_id),
                    approved_at=record.approved_at,
                    director_by=name(record.director_by_user_id),
                    director_at=record.director_at,
                    evidence=[e.file_name for e in evidence.get(record.id, [])],
                ),
            )
        )
    consent = await consent_of(session, file)
    return kyc_pdf.pack_index(
        kyc_pdf.PackFile(
            number=file.file_number,
            client=file.client_name,
            programme=file.program.name,
            office=file.office.name if file.office else None,
            status=STATUS_LABEL.get(file.status, file.status),
            stage=file.current_stage.name if file.current_stage else None,
            opened=file.opened_at,
            agent_of_record=file.agent_of_record,
            case_manager=name(file.case_manager_user_id),
            consent=None
            if consent is None
            else (
                f"{consent.on:%d %b %Y}, form version {consent.version}, "
                f"{METHOD_LABEL.get(consent.method, consent.method).lower()}"
            ),
            generated_by=current.user.full_name,
            generated_at=now_utc(),
        ),
        people,
        [
            kyc_pdf.PackDoc(
                owner=d.owner,
                name=d.name,
                status=d.status,
                version=d.version.version if d.version else None,
                file_name=d.version.file_name if d.version else None,
                verified_by=d.verified_by,
                verified_at=d.verified_at,
            )
            for d in await _pack_documents(session, file)
        ],
    )


# --- Consent ---------------------------------------------------------------------------------


async def _contact(session: AsyncSession, file: ProcessingFile) -> Contact:
    contact = await session.get(Contact, file.contact_id) if file.contact_id else None
    if contact is None:
        raise invalid("no_contact", "This file isn't linked to a client contact.")
    return contact


def _require_file_edit(current: CurrentUser, file: ProcessingFile) -> None:
    if not (current.can(FILES, "edit") or can_edit(current)):
        raise forbidden("You can view this file but not change it.")
    _open_file(file)


async def record_consent(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    body: ConsentIn,
) -> KycSummary:
    """Record the client's consent on their contact."""
    file = await get_file(session, current, file_id)
    _require_file_edit(current, file)
    form = await session.scalar(
        select(ConsentForm).where(
            ConsentForm.organization_id == current.organization_id,
            ConsentForm.version == body.version,
        )
    )
    if form is None or form.published_at is None:
        raise invalid("consent_form", "Choose a published version of the consent form.")
    if body.on > today():
        raise invalid("future_date", "The consent date can't be in the future.")
    contact = await _contact(session, file)
    before = contact.consent_version
    contact.consent_on, contact.consent_version = body.on, body.version
    contact.consent_method, contact.consent_notes = body.method, body.notes
    contact.consent_by_user_id, contact.consent_recorded_at = current.user.id, now_utc()
    session.add(
        _activity(
            file,
            current,
            "consent_recorded",
            meta={"version": body.version, "on": body.on.isoformat(), "method": body.method},
        )
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="contact",
        entity_id=contact.id,
        action="consent_recorded",
        changes={
            "version": [before, body.version],
            "on": body.on.isoformat(),
            "method": body.method,
            "file": file.file_number,
        },
        request=request,
    )
    await session.commit()
    return await summary(session, file, await _applicants(session, file.id))


async def withdraw_consent(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    file_id: uuid.UUID,
    reason: str,
) -> KycSummary:
    """Clear the client's consent (withdrawn, or recorded by mistake)."""
    file = await get_file(session, current, file_id)
    _require_file_edit(current, file)
    contact = await _contact(session, file)
    if contact.consent_on is None:
        raise invalid("no_consent", "No consent is recorded for this client.")
    before = {"on": contact.consent_on.isoformat(), "version": contact.consent_version}
    contact.consent_on, contact.consent_version, contact.consent_method = None, None, None
    contact.consent_notes, contact.consent_by_user_id, contact.consent_recorded_at = (
        None,
        None,
        None,
    )
    session.add(_activity(file, current, "consent_withdrawn", body=reason, meta=before))
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="contact",
        entity_id=contact.id,
        action="consent_withdrawn",
        changes={**before, "reason": reason, "file": file.file_number},
        request=request,
    )
    await session.commit()
    return await summary(session, file, await _applicants(session, file.id))


async def consent_pdf(session: AsyncSession, current: CurrentUser, file_id: uuid.UUID) -> bytes:
    """The newest consent form (published, else the draft) with the client's names filled in."""
    file = await get_file(session, current, file_id)
    form = await session.scalar(
        select(ConsentForm)
        .where(
            ConsentForm.organization_id == current.organization_id,
            ConsentForm.published_at.is_not(None),
        )
        .order_by(ConsentForm.version.desc())
        .limit(1)
    ) or await _newest_form(session, current.organization_id)
    if form is None:
        raise not_found("Consent form")
    members = [
        a.full_name
        for a in await _applicants(session, file.id)
        if a.is_included and a.relationship_ != "main"
    ]
    return kyc_pdf.consent_form(
        form.title,
        form.body,
        form.version,
        draft=form.published_at is None,
        client=file.client_name,
        members=members,
        reference=file.file_number,
    )


# --- Consent form versions (Settings) --------------------------------------------------------


async def _newest_form(session: AsyncSession, organization_id: uuid.UUID) -> ConsentForm | None:
    return await session.scalar(
        select(ConsentForm)
        .where(ConsentForm.organization_id == organization_id)
        .order_by(ConsentForm.version.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def forms(session: AsyncSession, current: CurrentUser) -> ConsentForms:
    """All consent form versions, newest first."""
    rows = (
        await session.scalars(
            select(ConsentForm)
            .where(ConsentForm.organization_id == current.organization_id)
            .order_by(ConsentForm.version.desc())
            .execution_options(populate_existing=True)
        )
    ).all()
    users = await _users(session, [r.published_by_user_id for r in rows])
    return ConsentForms(
        forms=[
            ConsentFormOut(
                id=r.id,
                version=r.version,
                title=r.title,
                body=r.body,
                published_at=r.published_at,
                published_by=_ref(users, r.published_by_user_id),
                updated_at=r.updated_at,
            )
            for r in rows
        ],
        can_edit=current.can(CONSENT_MENU, "edit"),
    )


async def save_draft(
    session: AsyncSession, request: Request, current: CurrentUser, body: ConsentFormIn
) -> ConsentForms:
    """Change the draft, or start a new draft version after the newest published one."""
    _require(current.can(CONSENT_MENU, "edit"), "You can read the consent form but not change it.")
    newest = await _newest_form(session, current.organization_id)
    if newest is not None and newest.published_at is None:
        form = newest
        form.title, form.body = body.title, body.body
    else:
        form = ConsentForm(
            organization_id=current.organization_id,
            version=(newest.version + 1) if newest else 1,
            title=body.title,
            body=body.body,
            created_by_user_id=current.user.id,
        )
        session.add(form)
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="consent_form",
        entity_id=form.id,
        action="consent_form_saved",
        changes={"version": form.version},
        request=request,
    )
    await session.commit()
    return await forms(session, current)


async def publish_draft(
    session: AsyncSession, request: Request, current: CurrentUser
) -> ConsentForms:
    """Publish the draft: staff record consent against it from now on (it can't change)."""
    _require(current.can(CONSENT_MENU, "edit"), "You can read the consent form but not change it.")
    newest = await _newest_form(session, current.organization_id)
    if newest is None or newest.published_at is not None:
        raise invalid("no_draft", "There is no draft to publish.")
    newest.published_at, newest.published_by_user_id = now_utc(), current.user.id
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="consent_form",
        entity_id=newest.id,
        action="consent_form_published",
        changes={"version": newest.version},
        request=request,
    )
    await session.commit()
    return await forms(session, current)


async def form_pdf(session: AsyncSession, current: CurrentUser, version: int) -> bytes:
    """A blank printable copy of one version."""
    form = await session.scalar(
        select(ConsentForm).where(
            ConsentForm.organization_id == current.organization_id,
            ConsentForm.version == version,
        )
    )
    if form is None:
        raise not_found("Consent form")
    return kyc_pdf.consent_form(
        form.title, form.body, form.version, draft=form.published_at is None
    )
