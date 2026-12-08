"""Partner onboarding: the application, KYC files, agreement generation and submission.

Every function takes the partner from the signed-in session, never from the request,
so one partner can never reach another's records. Files go to the partner's own
Google Drive folder (``<Root>/<code> - <name>/KYC|Agreements|Clients``).
"""

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, invalid, not_found
from app.core.phone import normalise_phone
from app.integrations.drive import DriveError, DriveNotConfiguredError, get_drive
from app.models.configuration import Program
from app.models.organization import Organization
from app.models.partners import (
    ENGAGEMENT_LABEL,
    ENGAGEMENT_TYPES,
    AgreementAnnex,
    AgreementCommission,
    AgreementTemplate,
    CommissionRate,
    Partner,
    PartnerAgreement,
    PartnerDocument,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.repositories.audit_repository import add_audit_log
from app.services import agreement_pdf, partner_email
from app.services.partner_auth_service import PartnerContext

log = logging.getLogger(__name__)

KYC_KINDS = {"company": ("trade_licence", "signatory_id"), "individual": ("id_passport",)}
KIND_LABEL = {
    "trade_licence": "Company trade licence",
    "signatory_id": "Signatory's ID / passport",
    "id_passport": "ID / passport",
    "agreement_generated": "Agreement (generated)",
    "agreement_signed": "Agreement (signed by partner)",
    "agreement_countersigned": "Agreement (countersigned by TEG)",
}
FILE_PART = {
    "trade_licence": "TradeLicence",
    "signatory_id": "SignatoryID",
    "id_passport": "IDPassport",
    "agreement_generated": "Agreement",
    "agreement_signed": "Agreement_signed",
    "agreement_countersigned": "Agreement_countersigned",
    "annex_generated": "Annex1",
    "annex_signed": "Annex1_signed",
    "annex_countersigned": "Annex1_countersigned",
}
MIME_EXT = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}
MAGIC = {
    "application/pdf": (b"%PDF",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
}
KYC_ALL = frozenset({"trade_licence", "signatory_id", "id_passport"})
EDITABLE = frozenset({"draft", "pending_signature", "changes_requested"})
LIVE_AGREEMENT = ("pending_signature", "under_review", "changes_requested", "approved", "active")
SUBFOLDERS = ("KYC", "Agreements", "Clients")
DETAIL_FIELDS = (
    "partner_type",
    "legal_name",
    "signatory_name",
    "contact_person_name",
    "contact_phone_e164",
    "contact_email",
    "address",
)
ADDRESS_KEYS = ("line1", "line2", "city", "country", "postcode")
# The partner's own to-dos (changes requested, sign) outrank waiting on TEG.
STATUS_ORDER = ("active", "changes_requested", "pending_signature", "under_review", "approved")


def _now() -> datetime:
    return datetime.now(UTC)


def _today(org: Organization) -> date:
    return datetime.now(ZoneInfo(org.timezone or "Asia/Dubai")).date()


def drive_unavailable(exc: Exception) -> AppError:
    """503 when Google Drive is not set up or refused.

    The cause goes to the server log (and the staff connection check), never to the partner.
    """
    log.warning("Google Drive problem: %s", exc)
    if isinstance(exc, DriveNotConfiguredError):
        return AppError(
            503,
            "drive_not_configured",
            "File uploads are not available right now. Please try again later.",
        )
    return AppError(
        503,
        "drive_unavailable",
        "Google Drive is not responding. Please try again in a few minutes.",
    )


def b2b_settings(org: Organization) -> dict[str, Any]:
    """The organisation's B2B settings with defaults."""
    return {"protection_months": 12, "max_file_mb": 10, **(org.settings or {}).get("b2b", {})}


# --- Reading ---------------------------------------------------------------------------------


async def engagements_of(session: AsyncSession, partner_id: uuid.UUID) -> list[PartnerEngagement]:
    """The partner's engagements (B2B Collaborator first)."""
    rows = (
        await session.scalars(
            select(PartnerEngagement).where(PartnerEngagement.partner_id == partner_id)
        )
    ).all()
    return sorted(rows, key=lambda e: ENGAGEMENT_TYPES.index(e.engagement_type))


async def programmes_of(
    session: AsyncSession, engagement_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[Program]]:
    """Programmes per engagement, by name."""
    out: dict[uuid.UUID, list[Program]] = {e: [] for e in engagement_ids}
    if not engagement_ids:
        return out
    rows = await session.execute(
        select(PartnerEngagementProgram.engagement_id, Program)
        .join(Program, Program.id == PartnerEngagementProgram.program_id)
        .where(PartnerEngagementProgram.engagement_id.in_(engagement_ids))
        .order_by(Program.name)
    )
    for engagement_id, program in rows.all():
        out[engagement_id].append(program)
    return out


async def agreements_of(
    session: AsyncSession, engagement_ids: list[uuid.UUID]
) -> list[PartnerAgreement]:
    """Every agreement version of these engagements, newest first."""
    if not engagement_ids:
        return []
    return list(
        (
            await session.scalars(
                select(PartnerAgreement)
                .where(PartnerAgreement.engagement_id.in_(engagement_ids))
                .order_by(PartnerAgreement.created_at.desc())
            )
        ).all()
    )


def current_agreement(
    agreements: list[PartnerAgreement], engagement_id: uuid.UUID
) -> PartnerAgreement | None:
    """The engagement's newest agreement that is not superseded."""
    for agreement in agreements:
        if agreement.engagement_id == engagement_id and agreement.status != "superseded":
            return agreement
    return None


async def documents_of(session: AsyncSession, partner_id: uuid.UUID) -> list[PartnerDocument]:
    """The partner's stored files, newest first."""
    return list(
        (
            await session.scalars(
                select(PartnerDocument)
                .where(PartnerDocument.partner_id == partner_id, PartnerDocument.status == "stored")
                .order_by(PartnerDocument.created_at.desc())
            )
        ).all()
    )


async def active_programs(session: AsyncSession, organization_id: uuid.UUID) -> list[Program]:
    """Programmes a partner can choose: active, offered to partners, not Business Formation."""
    return list(
        (
            await session.scalars(
                select(Program)
                .where(
                    Program.organization_id == organization_id,
                    Program.is_active.is_(True),
                    Program.is_business_formation.is_(False),
                    Program.offered_to_partners.is_(True),
                )
                .order_by(Program.name)
            )
        ).all()
    )


def refresh_status(partner: Partner, engagements: list[PartnerEngagement]) -> None:
    """Derive the partner's onboarding status from its engagements.

    Suspended and terminated are set by TEG and kept; otherwise the most advanced
    engagement decides (the portal opens once either agreement is active).
    """
    if partner.status in ("suspended", "terminated"):
        return
    statuses = {e.status for e in engagements}
    for status in STATUS_ORDER:
        if status in statuses:
            partner.status = "under_review" if status == "approved" else status
            return
    partner.status = "rejected" if statuses and statuses <= {"rejected"} else "draft"


def missing_steps(
    partner: Partner,
    engagements: list[PartnerEngagement],
    programmes: dict[uuid.UUID, list[Program]],
    documents: list[PartnerDocument],
) -> list[str]:
    """What still has to be filled in before agreements can be generated (empty = ready)."""
    missing = []
    if partner.partner_type not in KYC_KINDS:
        missing.append("Choose Company or Individual.")
        return missing
    company = partner.partner_type == "company"
    need = ["legal_name", "contact_phone_e164", "contact_email"]
    if company:
        need += ["signatory_name", "contact_person_name"]
    if any(not getattr(partner, f) for f in need):
        missing.append("Complete your details.")
    address = partner.address or {}
    if not all(address.get(k) for k in ("line1", "city", "country")):
        missing.append("Add your " + ("company" if company else "residential") + " address.")
    have = {d.kind for d in documents if d.replaced_at is None}
    for kind in KYC_KINDS[partner.partner_type]:
        if kind not in have:
            missing.append(f"Upload: {KIND_LABEL[kind]}.")
    if not engagements:
        missing.append("Choose at least one engagement type.")
    for engagement in engagements:
        if not programmes.get(engagement.id):
            missing.append(f"Choose programmes for {ENGAGEMENT_LABEL[engagement.engagement_type]}.")
    return missing


# --- Editing ---------------------------------------------------------------------------------


def _clean(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


async def _supersede_open_agreements(
    session: AsyncSession, engagements: list[PartnerEngagement]
) -> None:
    """Details changed: unsigned agreements are replaced by a new version on the next Generate."""
    ids = [e.id for e in engagements]
    for agreement in await agreements_of(session, ids):
        if agreement.status in ("pending_signature", "changes_requested"):
            agreement.status, agreement.superseded_at = "superseded", _now()
            await _set_annex_status(session, agreement.id, "superseded")
    for engagement in engagements:
        if engagement.status in ("pending_signature", "changes_requested"):
            engagement.status = "draft"


async def _set_annex_status(
    session: AsyncSession, agreement_id: uuid.UUID, status: str, **values: Any
) -> None:
    for annex in (
        await session.scalars(
            select(AgreementAnnex).where(AgreementAnnex.agreement_id == agreement_id)
        )
    ).all():
        if annex.status not in ("superseded", "rejected"):
            annex.status = status
            for key, value in values.items():
                setattr(annex, key, value)


async def update_application(
    session: AsyncSession, request: Request, context: PartnerContext, changes: dict[str, Any]
) -> None:
    """Save one step of the application (details, partner type, engagements and programmes).

    Raises:
        AppError: 409 when the application is with TEG (under review or later), 422 on bad values.
    """
    partner = context.partner
    if partner.status not in EDITABLE:
        raise AppError(
            409,
            "not_editable",
            "Your application is with TEG for review, so it can't be changed now.",
        )
    engagements = await engagements_of(session, partner.id)
    before = {f: getattr(partner, f) for f in DETAIL_FIELDS}
    changed = False

    if "partner_type" in changes:
        if changes["partner_type"] not in KYC_KINDS:
            raise invalid("invalid_partner_type", "Choose Company or Individual.")
        partner.partner_type = changes["partner_type"]
    for field in ("legal_name", "signatory_name", "contact_person_name"):
        if field in changes:
            setattr(partner, field, _clean(changes[field]))
    if "contact_email" in changes:
        email = _clean(changes["contact_email"])
        if email and "@" not in email:
            raise invalid("invalid_email", "Enter a valid contact email.")
        partner.contact_email = email.lower() if email else None
    if "contact_phone" in changes:
        phone = normalise_phone(_clean(changes["contact_phone"]), default_region="AE")
        if phone is not None and phone.e164 is None:
            raise invalid(
                "invalid_phone",
                "Enter a valid contact number with its country code, e.g. +971 50 123 4567.",
            )
        partner.contact_phone_e164 = phone.e164 if phone else None
    if "address" in changes and isinstance(changes["address"], dict):
        partner.address = {k: _clean(changes["address"].get(k)) for k in ADDRESS_KEYS}
    if partner.partner_type == "individual":
        partner.signatory_name = partner.contact_person_name = (
            None  # the individual signs and is the contact
        )
    changed = before != {f: getattr(partner, f) for f in DETAIL_FIELDS}

    if "engagements" in changes and changes["engagements"] is not None:
        changed |= await _set_engagements(session, partner, engagements, changes["engagements"])
        engagements = await engagements_of(session, partner.id)

    if changed:
        await _supersede_open_agreements(session, engagements)
        refresh_status(partner, engagements)
    await session.commit()


async def _set_engagements(
    session: AsyncSession,
    partner: Partner,
    engagements: list[PartnerEngagement],
    wanted: dict[str, list[uuid.UUID]],
) -> bool:
    """Match the engagements and programmes to ``wanted``; returns whether anything changed."""
    valid = {p.id for p in await active_programs(session, partner.organization_id)}
    by_type = {e.engagement_type: e for e in engagements}
    changed = False
    for engagement_type in ENGAGEMENT_TYPES:
        programme_ids = {uuid.UUID(str(p)) for p in (wanted.get(engagement_type) or [])}
        if programme_ids - valid:
            raise invalid("invalid_programme", "One of the programmes is not available.")
        engagement = by_type.get(engagement_type)
        if not programme_ids:
            if engagement is None:
                continue
            submitted = await session.scalar(
                select(func.count())
                .select_from(PartnerAgreement)
                .where(
                    PartnerAgreement.engagement_id == engagement.id,
                    PartnerAgreement.status.notin_(("pending_signature", "superseded")),
                )
            )
            if submitted:
                raise invalid(
                    "engagement_in_review",
                    "This engagement was already sent to TEG and can't be removed.",
                )
            await session.delete(engagement)
            changed = True
            continue
        if engagement is None:
            engagement = PartnerEngagement(
                organization_id=partner.organization_id,
                partner_id=partner.id,
                engagement_type=engagement_type,
            )
            session.add(engagement)
            await session.flush()
            changed = True
        current = set(
            (
                await session.scalars(
                    select(PartnerEngagementProgram.program_id).where(
                        PartnerEngagementProgram.engagement_id == engagement.id
                    )
                )
            ).all()
        )
        if current != programme_ids:
            await session.execute(
                delete(PartnerEngagementProgram).where(
                    PartnerEngagementProgram.engagement_id == engagement.id,
                    PartnerEngagementProgram.program_id.notin_(programme_ids),
                )
            )
            for program_id in programme_ids - current:
                session.add(
                    PartnerEngagementProgram(engagement_id=engagement.id, program_id=program_id)
                )
            changed = True
    await session.flush()
    return changed


# --- Files -----------------------------------------------------------------------------------


async def ensure_folders(session: AsyncSession, partner: Partner) -> dict[str, str]:
    """Create ``<Root>/<code> - <name>/`` with KYC, Agreements and Clients, once."""
    if partner.drive_folder_id and all(k in (partner.drive_subfolders or {}) for k in SUBFOLDERS):
        return partner.drive_subfolders
    name = f"{partner.code} - {partner.legal_name or partner.contact_email or 'Partner'}"
    try:
        drive = get_drive()
        folder = partner.drive_folder_id or await drive.create_folder(name, drive.root_folder_id)
        subfolders = dict(partner.drive_subfolders or {})
        for sub in SUBFOLDERS:
            if sub not in subfolders:
                subfolders[sub] = await drive.create_folder(sub, folder)
    except DriveError as exc:
        raise drive_unavailable(exc) from exc
    partner.drive_folder_id, partner.drive_subfolders = folder, subfolders
    await session.flush()
    return subfolders


def _file_name(
    partner: Partner,
    kind: str,
    *,
    agreement: PartnerAgreement | None,
    mime_type: str,
    annex_version: int | None = None,
) -> str:
    prefix = agreement.reference if agreement else partner.code
    version = (
        annex_version if annex_version is not None else (agreement.version if agreement else None)
    )
    suffix = f"_v{version}" if version is not None else ""
    return f"{prefix}_{FILE_PART[kind]}{suffix}.{MIME_EXT[mime_type]}"


@dataclass
class UploadTicket:
    """A pending upload: the browser PUTs the file to ``upload_url``."""

    document_id: uuid.UUID
    upload_url: str


async def start_upload(
    session: AsyncSession,
    request: Request,
    partner: Partner,
    *,
    kind: str,
    mime_type: str,
    size_bytes: int,
    agreement: PartnerAgreement | None,
    partner_user_id: uuid.UUID | None,
    staff_user_id: uuid.UUID | None,
    lead: Any = None,
    file_name: str | None = None,
    annex_version: int | None = None,
) -> UploadTicket:
    """Check the file, then open a Drive upload session in the right subfolder.

    KYC files go to ``KYC/``, agreements and annexes to ``Agreements/``, and client
    documents to ``Clients/<client name>/`` (``lead`` is that client).
    """
    org = await session.get(Organization, partner.organization_id)
    assert org is not None
    limit_mb = int(b2b_settings(org)["max_file_mb"])
    if mime_type not in MIME_EXT:
        raise invalid("file_type", "Upload a PDF, JPG or PNG file.")
    if size_bytes <= 0 or size_bytes > limit_mb * 1024 * 1024:
        raise invalid("file_size", f"Files can be up to {limit_mb} MB.")
    folder = await folder_for(session, partner, kind, lead)
    name = file_name or _file_name(
        partner, kind, agreement=agreement, mime_type=mime_type, annex_version=annex_version
    )
    origin = request.headers.get("origin") or partner_email.web_link("")
    try:
        url = await get_drive().start_upload(name, mime_type, size_bytes, folder, origin)
    except DriveError as exc:
        raise drive_unavailable(exc) from exc
    document = PartnerDocument(
        organization_id=partner.organization_id,
        partner_id=partner.id,
        kind=kind,
        file_name=name,
        mime_type=mime_type,
        size_bytes=size_bytes,
        status="pending",
        uploaded_by_partner_user_id=partner_user_id,
        uploaded_by_user_id=staff_user_id,
        lead_id=lead.id if lead is not None else None,
    )
    session.add(document)
    await session.commit()
    return UploadTicket(document_id=document.id, upload_url=url)


def _folder_key(kind: str, lead_id: uuid.UUID | None) -> str:
    if kind == "client_document":
        return f"client:{lead_id}"
    return "Agreements" if kind.startswith(("agreement", "annex")) else "KYC"


async def folder_for(session: AsyncSession, partner: Partner, kind: str, lead: Any = None) -> str:
    """The Drive folder for this kind of file (creating ``Clients/<client>/`` when needed)."""
    folders = await ensure_folders(session, partner)
    key = _folder_key(kind, lead.id if lead is not None else None)
    if key in folders:
        return folders[key]
    name = (f"{lead.first_name} {lead.last_name or ''}".strip() or "Client") if lead else "Client"
    try:
        folder = await get_drive().create_folder(f"{name} ({str(lead.id)[:8]})", folders["Clients"])
    except DriveError as exc:
        raise drive_unavailable(exc) from exc
    partner.drive_subfolders = {**folders, key: folder}
    await session.flush()
    return folder


async def confirm_upload(
    session: AsyncSession, partner: Partner, document_id: uuid.UUID, drive_file_id: str
) -> PartnerDocument:
    """Check the file Google received (right folder, size, real PDF/JPG/PNG) and record it.

    Raises:
        AppError: 404 unknown upload, 422 when the file doesn't match what was announced.
    """
    document = await session.scalar(
        select(PartnerDocument).where(
            PartnerDocument.id == document_id, PartnerDocument.partner_id == partner.id
        )
    )
    if document is None or document.status != "pending":
        raise not_found("Upload")
    folders = partner.drive_subfolders or {}
    expected = folders.get(_folder_key(document.kind, document.lead_id))
    taken = await session.scalar(
        select(PartnerDocument.id).where(PartnerDocument.drive_file_id == drive_file_id)
    )
    try:
        drive = get_drive()
        file = await drive.get_file(drive_file_id)
        content = (
            await drive.download(drive_file_id) if expected in file.parents and not taken else b""
        )
    except DriveError as exc:
        raise invalid(
            "upload_not_found", "We couldn't find the uploaded file. Please upload it again."
        ) from exc
    if expected not in file.parents or taken or file.size != document.size_bytes:
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    if not content.startswith(MAGIC[document.mime_type]):
        document.status = "failed"
        try:
            await drive.delete(drive_file_id)
        except DriveError:
            pass  # the file stays in the partner's folder; it is never linked
        await session.commit()
        raise invalid("file_type", "That file isn't a valid PDF, JPG or PNG.")
    document.drive_file_id = drive_file_id
    document.sha256 = hashlib.sha256(content).hexdigest()
    document.status = "stored"
    if document.kind in KYC_ALL:  # a newer upload replaces the older one of that kind
        for older in (
            await session.scalars(
                select(PartnerDocument).where(
                    PartnerDocument.partner_id == partner.id,
                    PartnerDocument.kind == document.kind,
                    PartnerDocument.status == "stored",
                    PartnerDocument.id != document.id,
                    PartnerDocument.replaced_at.is_(None),
                )
            )
        ).all():
            older.replaced_at = _now()
    await session.flush()
    return document


async def read_document(
    session: AsyncSession, partner_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[PartnerDocument, bytes]:
    """A stored file of this partner, with its contents."""
    document = await session.scalar(
        select(PartnerDocument).where(
            PartnerDocument.id == document_id,
            PartnerDocument.partner_id == partner_id,
            PartnerDocument.status == "stored",
        )
    )
    if document is None or not document.drive_file_id:
        raise not_found("Document")
    try:
        return document, await get_drive().download(document.drive_file_id)
    except DriveError as exc:
        raise drive_unavailable(exc) from exc


# --- Partner actions ---------------------------------------------------------------------------


async def kyc_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    *,
    kind: str,
    mime_type: str,
    size_bytes: int,
    agreement_id: uuid.UUID | None,
) -> UploadTicket:
    """Start a partner upload: a KYC file, or the signed copy of one of their agreements."""
    partner = context.partner
    agreement = None
    if kind == "agreement_signed":
        agreement = await partner_agreement(session, partner.id, agreement_id)
        if agreement.status not in ("pending_signature", "changes_requested"):
            raise AppError(409, "not_editable", "This agreement is already with TEG.")
    else:
        if partner.status not in EDITABLE:
            raise AppError(
                409,
                "not_editable",
                "Your application is with TEG for review, so it can't be changed now.",
            )
        if partner.partner_type not in KYC_KINDS or kind not in KYC_KINDS[partner.partner_type]:
            raise invalid("invalid_kind", "That document isn't needed for your partner type.")
        if not partner.legal_name:
            raise invalid(
                "details_first", "Please complete your details before uploading documents."
            )
    return await start_upload(
        session,
        request,
        partner,
        kind=kind,
        mime_type=mime_type,
        size_bytes=size_bytes,
        agreement=agreement,
        partner_user_id=context.user.id,
        staff_user_id=None,
    )


async def partner_agreement(
    session: AsyncSession, partner_id: uuid.UUID, agreement_id: uuid.UUID | None
) -> PartnerAgreement:
    """One of this partner's agreements (404 for anyone else's)."""
    agreement = await session.scalar(
        select(PartnerAgreement)
        .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
        .where(PartnerAgreement.id == agreement_id, PartnerEngagement.partner_id == partner_id)
    )
    if agreement is None:
        raise not_found("Agreement")
    return agreement


async def complete_partner_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    document_id: uuid.UUID,
    drive_file_id: str,
    agreement_id: uuid.UUID | None,
) -> PartnerDocument:
    """Confirm a partner's upload; a signed agreement is linked to its agreement."""
    partner = context.partner
    pending = await session.scalar(
        select(PartnerDocument).where(
            PartnerDocument.id == document_id, PartnerDocument.partner_id == partner.id
        )
    )
    agreement = None
    if pending is not None and pending.kind == "agreement_signed":
        agreement = await partner_agreement(session, partner.id, agreement_id)
        if agreement.status not in ("pending_signature", "changes_requested"):
            raise AppError(409, "not_editable", "This agreement is already with TEG.")
    document = await confirm_upload(session, partner, document_id, drive_file_id)
    if agreement is not None:
        agreement.signed_doc_id = document.id
    elif partner.status not in EDITABLE:
        raise AppError(
            409,
            "not_editable",
            "Your application is with TEG for review, so it can't be changed now.",
        )
    await session.commit()
    return document


async def _rate_for(
    session: AsyncSession,
    partner: Partner,
    program_id: uuid.UUID,
    engagement_type: str,
    component: str = "commission",
) -> CommissionRate | None:
    """The partner's own rate if set, otherwise the standard one (or none: to be agreed)."""
    rows = (
        await session.scalars(
            select(CommissionRate).where(
                CommissionRate.organization_id == partner.organization_id,
                CommissionRate.program_id == program_id,
                CommissionRate.engagement_type == engagement_type,
                CommissionRate.component == component,
                CommissionRate.is_active.is_(True),
                (CommissionRate.partner_id == partner.id) | CommissionRate.partner_id.is_(None),
            )
        )
    ).all()
    own = [r for r in rows if r.partner_id is not None]
    return (own or rows or [None])[0]


async def annex_row(
    session: AsyncSession, partner: Partner, program: Program, engagement_type: str
) -> agreement_pdf.AnnexRow:
    """One programme's Annex 1 row: its commission and its professional/processing fee."""
    commission = await _rate_for(session, partner, program.id, engagement_type, "commission")
    fee = await _rate_for(session, partner, program.id, engagement_type, "professional_fee")
    return agreement_pdf.AnnexRow(
        program.name,
        commission.rate_type if commission else None,
        commission.rate_value if commission else None,
        commission.currency if commission else None,
        commission.notes if commission else None,
        fee_rate_type=fee.rate_type if fee else None,
        fee_rate_value=fee.rate_value if fee else None,
        fee_currency=fee.currency if fee else None,
        fee_notes=fee.notes if fee else None,
    )


def frozen_row(
    annex_id: uuid.UUID, program: Program, row: agreement_pdf.AnnexRow
) -> AgreementCommission:
    """The Annex 1 row as stored (it never changes afterwards)."""
    return AgreementCommission(
        annex_id=annex_id,
        program_id=program.id,
        program_name=program.name,
        rate_type=row.rate_type,
        rate_value=Decimal(row.rate_value) if row.rate_value is not None else None,
        currency=row.currency,
        notes=row.notes,
        fee_rate_type=row.fee_rate_type,
        fee_rate_value=Decimal(row.fee_rate_value) if row.fee_rate_value is not None else None,
        fee_currency=row.fee_currency,
        fee_notes=row.fee_notes,
    )


def partner_fields(
    partner: Partner, programmes: list[Program], reference: str, generated: datetime
) -> dict[str, str]:
    """The merge fields printed on an agreement."""
    address = partner.address or {}
    return {
        "partner_type": "Company" if partner.partner_type == "company" else "Individual",
        "legal_name": partner.legal_name or "",
        "signatory_name": partner.signatory_name or partner.legal_name or "",
        "contact_person_name": partner.contact_person_name or partner.legal_name or "",
        "phone": partner.contact_phone_e164 or "",
        "email": partner.contact_email or "",
        "address": ", ".join(str(address[k]) for k in ADDRESS_KEYS if address.get(k)),
        "programmes": ", ".join(p.name for p in programmes),
        "reference": reference,
        "date": f"{generated:%d %B %Y}",
    }


async def generate_agreements(
    session: AsyncSession, request: Request, context: PartnerContext
) -> int:
    """Step 6: one agreement PDF (with Annex 1) per engagement that has none yet.

    Returns how many were generated. Raises 422 with what's missing when not ready.
    """
    partner = context.partner
    if partner.status not in EDITABLE:
        raise AppError(
            409,
            "not_editable",
            "Your application is with TEG for review, so it can't be changed now.",
        )
    engagements = await engagements_of(session, partner.id)
    programmes = await programmes_of(session, [e.id for e in engagements])
    documents = await documents_of(session, partner.id)
    missing = missing_steps(partner, engagements, programmes, documents)
    if missing:
        raise invalid("application_incomplete", " ".join(missing))
    agreements = await agreements_of(session, [e.id for e in engagements])
    org = await session.get(Organization, partner.organization_id)
    assert org is not None
    folders = await ensure_folders(session, partner)
    generated = 0
    for engagement in engagements:
        if current_agreement(agreements, engagement.id) is not None:
            continue
        template = await session.scalar(
            select(AgreementTemplate)
            .where(
                AgreementTemplate.organization_id == partner.organization_id,
                AgreementTemplate.engagement_type == engagement.engagement_type,
                AgreementTemplate.is_active.is_(True),
            )
            .order_by(AgreementTemplate.version.desc())
            .limit(1)
        )
        if template is None:
            raise AppError(
                503, "no_template", "TEG hasn't set up this agreement yet. Please try again later."
            )
        earlier = [a for a in agreements if a.engagement_id == engagement.id]
        if earlier:
            reference, version = earlier[0].reference, max(a.version for a in earlier) + 1
        else:
            number = await session.scalar(text("SELECT nextval('partner_agreement_ref_seq')"))
            reference, version = f"TEG-B2B-{_today(org).year}-{number:04d}", 1
        now = _now()
        chosen = programmes[engagement.id]
        rows = []
        for program in chosen:
            rows.append(await annex_row(session, partner, program, engagement.engagement_type))
        pdf = agreement_pdf.render(
            agreement_pdf.AgreementData(
                title=template.title,
                reference=reference,
                version=version,
                generated_on=_today(org),
                engagement_label=ENGAGEMENT_LABEL[engagement.engagement_type],
                engagement_type=engagement.engagement_type,
                partner_type=partner.partner_type or "company",
                fields=partner_fields(partner, chosen, reference, now),
                clauses=template.clauses,
                annex=rows,
            )
        )
        name = f"{reference}_Agreement_v{version}.pdf"
        try:
            file_id = await get_drive().upload_bytes(
                name, "application/pdf", pdf, folders["Agreements"]
            )
        except DriveError as exc:
            raise drive_unavailable(exc) from exc
        sha = hashlib.sha256(pdf).hexdigest()
        document = PartnerDocument(
            organization_id=partner.organization_id,
            partner_id=partner.id,
            kind="agreement_generated",
            drive_file_id=file_id,
            file_name=name,
            mime_type="application/pdf",
            size_bytes=len(pdf),
            sha256=sha,
            status="stored",
            uploaded_by_partner_user_id=context.user.id,
        )
        session.add(document)
        await session.flush()
        agreement = PartnerAgreement(
            organization_id=partner.organization_id,
            engagement_id=engagement.id,
            template_id=template.id,
            reference=reference,
            version=version,
            generated_doc_id=document.id,
            sha256=sha,
            status="pending_signature",
        )
        session.add(agreement)
        await session.flush()
        annex = AgreementAnnex(
            organization_id=partner.organization_id,
            agreement_id=agreement.id,
            version=1,
            reason="original",
            generated_doc_id=document.id,
            status="pending_signature",
        )
        session.add(annex)
        await session.flush()
        for program, row in zip(chosen, rows, strict=True):
            session.add(frozen_row(annex.id, program, row))
        engagement.status = "pending_signature"
        generated += 1
    partner.declaration_at = _now()
    refresh_status(partner, engagements)
    await session.commit()
    return generated


async def submit(session: AsyncSession, request: Request, context: PartnerContext) -> None:
    """Send the signed agreements to TEG for review.

    Raises:
        AppError: 422 when an agreement still needs its signed copy (or none was generated).
    """
    partner = context.partner
    if partner.status in ("suspended", "terminated", "rejected"):
        raise AppError(409, "not_editable", "This partner account is closed or suspended.")
    engagements = await engagements_of(session, partner.id)
    agreements = await agreements_of(session, [e.id for e in engagements])
    to_send = []
    for engagement in engagements:
        agreement = current_agreement(agreements, engagement.id)
        if agreement is None:
            raise invalid("generate_first", "Generate your agreements first.")
        if agreement.status in ("pending_signature", "changes_requested"):
            if agreement.signed_doc_id is None:
                raise invalid(
                    "signed_copy_missing",
                    f"Upload the signed {ENGAGEMENT_LABEL[engagement.engagement_type]} agreement.",
                )
            to_send.append((engagement, agreement))
    if not to_send:
        raise invalid("nothing_to_submit", "There is nothing to send.")
    for engagement, agreement in to_send:
        agreement.status = "under_review"
        await _set_annex_status(session, agreement.id, "under_review")
        engagement.status = "under_review"
    partner.submitted_at = _now()
    refresh_status(partner, engagements)
    add_audit_log(
        session,
        organization_id=partner.organization_id,
        actor_user_id=None,
        entity_type="partner",
        entity_id=partner.id,
        action="partner_submitted",
        changes={"agreements": [None, [a.reference for _, a in to_send]]},
        request=request,
    )
    await partner_email.send(
        session,
        organization_id=partner.organization_id,
        to=context.user.email,
        template="partner_submitted",
        subject="We've received your signed agreement",
        paragraphs=[
            "Thank you. TEG has received your signed agreement "
            f"({', '.join(a.reference for _, a in to_send)}).",
            "Our partnerships team will review it and email you once it is approved "
            "and countersigned, "
            "or if anything needs changing.",
        ],
        link=("Open the Partner Portal", partner_email.web_link("/partner")),
    )
    await session.commit()
