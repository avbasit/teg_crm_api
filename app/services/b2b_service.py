"""TEG staff side of the B2B channel.

Review, countersign, partner status, rates, templates and settings.

Only Super Admin, Administrator and Partnerships Manager hold these rights (menu grid).
Every decision and every staff download of a partner file is written to ``audit_logs``.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import get_settings
from app.core.errors import AppError, forbidden, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.integrations.email import email_configured
from app.models.configuration import Program
from app.models.leads import Activity, Lead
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
    PartnerUser,
)
from app.repositories.audit_repository import add_audit_log
from app.services import agreement_pdf, partner_email, partner_service, referral_service
from app.services.access import CurrentUser
from app.services.partner_service import UploadTicket

QUEUE_STATUSES = ("under_review", "approved", "changes_requested")


def _now() -> datetime:
    return datetime.now(UTC)


def _audit(
    session: AsyncSession,
    current: CurrentUser,
    request: Request | None,
    entity: str,
    entity_id: uuid.UUID,
    action: str,
    **changes: Any,
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type=entity,
        entity_id=entity_id,
        action=action,
        changes={k: v for k, v in changes.items()} or None,
        request=request,
    )


async def _partner(session: AsyncSession, current: CurrentUser, partner_id: uuid.UUID) -> Partner:
    partner = await session.scalar(
        select(Partner).where(
            Partner.id == partner_id, Partner.organization_id == current.organization_id
        )
    )
    if partner is None:
        raise not_found("Partner")
    return partner


async def _agreement(
    session: AsyncSession, current: CurrentUser, agreement_id: uuid.UUID
) -> tuple[PartnerAgreement, PartnerEngagement, Partner]:
    row = (
        await session.execute(
            select(PartnerAgreement, PartnerEngagement, Partner)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                PartnerAgreement.id == agreement_id,
                Partner.organization_id == current.organization_id,
            )
        )
    ).first()
    if row is None:
        raise not_found("Agreement")
    return row[0], row[1], row[2]


async def login_email(session: AsyncSession, partner_id: uuid.UUID) -> str | None:
    """The partner's portal login email."""
    return await session.scalar(
        select(PartnerUser.email).where(PartnerUser.partner_id == partner_id)
    )


# --- Lists -----------------------------------------------------------------------------------


async def list_applications(
    session: AsyncSession, current: CurrentUser, status: str | None
) -> list[dict[str, Any]]:
    """Agreements waiting for TEG: under review, approved (to countersign), changes requested."""
    statuses = (status,) if status in QUEUE_STATUSES else QUEUE_STATUSES
    rows = (
        await session.execute(
            select(PartnerAgreement, PartnerEngagement, Partner)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                Partner.organization_id == current.organization_id,
                PartnerAgreement.status.in_(statuses),
            )
            .order_by(Partner.submitted_at.asc().nulls_last(), PartnerAgreement.created_at)
        )
    ).all()
    annex_rows = (
        await session.execute(
            select(AgreementAnnex, PartnerAgreement, PartnerEngagement, Partner)
            .join(PartnerAgreement, PartnerAgreement.id == AgreementAnnex.agreement_id)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                Partner.organization_id == current.organization_id,
                AgreementAnnex.version > 1,
                AgreementAnnex.status.in_(statuses),
            )
            .order_by(AgreementAnnex.updated_at)
        )
    ).all()
    amendments = [
        {
            "kind": "annex",
            "annex_id": x.id,
            "annex_version": x.version,
            "agreement_id": a.id,
            "reference": a.reference,
            "version": a.version,
            "status": x.status,
            "engagement_type": e.engagement_type,
            "partner_id": p.id,
            "partner_code": p.code,
            "partner_name": p.legal_name,
            "partner_type": p.partner_type,
            "submitted_at": x.updated_at,
            "updated_at": x.updated_at,
        }
        for x, a, e, p in annex_rows
    ]
    return amendments + [
        {
            "agreement_id": a.id,
            "reference": a.reference,
            "version": a.version,
            "status": a.status,
            "engagement_type": e.engagement_type,
            "partner_id": p.id,
            "partner_code": p.code,
            "partner_name": p.legal_name,
            "partner_type": p.partner_type,
            "submitted_at": p.submitted_at,
            "updated_at": a.updated_at,
        }
        for a, e, p in rows
    ]


async def list_partners(
    session: AsyncSession,
    current: CurrentUser,
    status: str | None,
    search: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Partners, newest first, with their engagement types."""
    query = select(Partner).where(Partner.organization_id == current.organization_id)
    if status:
        query = query.where(Partner.status == status)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(
            or_(
                Partner.legal_name.ilike(like),
                Partner.code.ilike(like),
                Partner.referral_code.ilike(like),
                Partner.contact_email.ilike(like),
            )
        )
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    partners = (
        await session.scalars(query.order_by(Partner.created_at.desc()).limit(limit).offset(offset))
    ).all()
    engagement_rows = (
        (
            await session.execute(
                select(
                    PartnerEngagement.partner_id,
                    PartnerEngagement.engagement_type,
                    PartnerEngagement.status,
                ).where(PartnerEngagement.partner_id.in_([p.id for p in partners]))
            )
        ).all()
        if partners
        else []
    )
    by_partner: dict[uuid.UUID, list[dict[str, str]]] = {}
    for partner_id, engagement_type, engagement_status in engagement_rows:
        by_partner.setdefault(partner_id, []).append(
            {"engagement_type": engagement_type, "status": engagement_status}
        )
    items = [
        {
            "id": p.id,
            "code": p.code,
            "referral_code": p.referral_code,
            "legal_name": p.legal_name,
            "partner_type": p.partner_type,
            "status": p.status,
            "contact_email": p.contact_email,
            "created_at": p.created_at,
            "submitted_at": p.submitted_at,
            "approved_at": p.approved_at,
            "engagements": sorted(
                by_partner.get(p.id, []), key=lambda e: ENGAGEMENT_TYPES.index(e["engagement_type"])
            ),
        }
        for p in partners
    ]
    return items, total


async def annex_rows(
    session: AsyncSession, agreement_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[AgreementCommission]]:
    """Annex 1 (version 1) commission rows per agreement."""
    out: dict[uuid.UUID, list[AgreementCommission]] = {a: [] for a in agreement_ids}
    if not agreement_ids:
        return out
    rows = (
        await session.execute(
            select(AgreementAnnex.agreement_id, AgreementCommission)
            .join(AgreementCommission, AgreementCommission.annex_id == AgreementAnnex.id)
            .where(AgreementAnnex.agreement_id.in_(agreement_ids), AgreementAnnex.version == 1)
            .order_by(AgreementCommission.program_name)
        )
    ).all()
    for agreement_id, row in rows:
        out[agreement_id].append(row)
    return out


async def partner_profile(session: AsyncSession, partner: Partner) -> dict[str, Any]:
    """One partner: details, files, engagements and every agreement version."""
    engagements = await partner_service.engagements_of(session, partner.id)
    programmes = await partner_service.programmes_of(session, [e.id for e in engagements])
    agreements = await partner_service.agreements_of(session, [e.id for e in engagements])
    documents = await partner_service.documents_of(session, partner.id)
    annexes = await annex_rows(session, [a.id for a in agreements])
    return {
        "partner": partner,
        "login_email": await login_email(session, partner.id),
        "engagements": engagements,
        "programmes": programmes,
        "agreements": agreements,
        "documents": documents,
        "annexes": annexes,
        "missing": partner_service.missing_steps(partner, engagements, programmes, documents),
    }


# --- Review ----------------------------------------------------------------------------------


async def _tell_partner(
    session: AsyncSession, partner: Partner, template: str, subject: str, paragraphs: list[str]
) -> None:
    to = await login_email(session, partner.id)
    if to:
        await partner_email.send(
            session,
            organization_id=partner.organization_id,
            to=to,
            template=template,
            subject=subject,
            paragraphs=paragraphs,
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )


async def approve(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    agreement_id: uuid.UUID,
    note: str | None,
) -> None:
    """Signature and reference checked: the agreement waits for TEG's countersignature."""
    agreement, engagement, partner = await _agreement(session, current, agreement_id)
    if agreement.status != "under_review":
        raise AppError(409, "wrong_status", "Only agreements under review can be approved.")
    agreement.status, agreement.reviewed_by_user_id, agreement.reviewed_at = (
        "approved",
        current.user.id,
        _now(),
    )
    agreement.review_note = note
    engagement.status = "approved"
    await partner_service._set_annex_status(session, agreement.id, "approved")  # noqa: SLF001
    await referral_service.ensure_code(session, partner)
    partner_service.refresh_status(
        partner, await partner_service.engagements_of(session, partner.id)
    )
    _audit(
        session,
        current,
        request,
        "partner_agreement",
        agreement.id,
        "agreement_approved",
        reference=[None, agreement.reference],
        note=[None, note],
    )
    await session.commit()


async def request_changes(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    agreement_id: uuid.UUID,
    reason: str,
) -> None:
    """Send the agreement back to the partner with a reason (they fix it and submit again)."""
    agreement, engagement, partner = await _agreement(session, current, agreement_id)
    if agreement.status not in ("under_review", "approved"):
        raise AppError(409, "wrong_status", "Only agreements with TEG can be sent back.")
    agreement.status, agreement.reviewed_by_user_id, agreement.reviewed_at = (
        "changes_requested",
        current.user.id,
        _now(),
    )
    agreement.review_note = reason
    engagement.status = "changes_requested"
    await partner_service._set_annex_status(session, agreement.id, "changes_requested")  # noqa: SLF001
    partner_service.refresh_status(
        partner, await partner_service.engagements_of(session, partner.id)
    )
    _audit(
        session,
        current,
        request,
        "partner_agreement",
        agreement.id,
        "agreement_changes_requested",
        reference=[None, agreement.reference],
        reason=[None, reason],
    )
    await _tell_partner(
        session,
        partner,
        "partner_changes_requested",
        "TEG has asked for changes to your application",
        [
            f"TEG has reviewed your {ENGAGEMENT_LABEL[engagement.engagement_type]} agreement "
            f"({agreement.reference}) "
            "and needs a change before it can be approved:",
            reason,
            "Please sign in, make the change and send it again.",
        ],
    )
    await session.commit()


async def reject(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    agreement_id: uuid.UUID,
    reason: str,
) -> None:
    """Turn the agreement down (the partner is rejected when none of its engagements remain)."""
    agreement, engagement, partner = await _agreement(session, current, agreement_id)
    if agreement.status not in ("under_review", "approved", "changes_requested"):
        raise AppError(409, "wrong_status", "This agreement can't be rejected now.")
    agreement.status, agreement.reviewed_by_user_id, agreement.reviewed_at = (
        "rejected",
        current.user.id,
        _now(),
    )
    agreement.review_note = reason
    engagement.status = "rejected"
    await partner_service._set_annex_status(session, agreement.id, "rejected")  # noqa: SLF001
    partner_service.refresh_status(
        partner, await partner_service.engagements_of(session, partner.id)
    )
    _audit(
        session,
        current,
        request,
        "partner_agreement",
        agreement.id,
        "agreement_rejected",
        reference=[None, agreement.reference],
        reason=[None, reason],
    )
    await _tell_partner(
        session,
        partner,
        "partner_rejected",
        "Your TEG partner application",
        [
            f"Thank you for applying. TEG is unable to approve your "
            f"{ENGAGEMENT_LABEL[engagement.engagement_type]} "
            f"agreement ({agreement.reference}).",
            reason,
        ],
    )
    await session.commit()


async def countersign_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    agreement_id: uuid.UUID,
    mime_type: str,
    size_bytes: int,
) -> UploadTicket:
    """Start uploading TEG's countersigned copy of an approved agreement."""
    agreement, _engagement, partner = await _agreement(session, current, agreement_id)
    if agreement.status != "approved":
        raise AppError(
            409, "wrong_status", "Approve the agreement before uploading the countersigned copy."
        )
    if mime_type != "application/pdf":
        raise invalid("file_type", "Upload the countersigned agreement as a PDF.")
    return await partner_service.start_upload(
        session,
        request,
        partner,
        kind="agreement_countersigned",
        mime_type=mime_type,
        size_bytes=size_bytes,
        agreement=agreement,
        partner_user_id=None,
        staff_user_id=current.user.id,
    )


async def countersign_complete(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    agreement_id: uuid.UUID,
    document_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """The executed copy is stored: the agreement, its engagement and the partner become Active."""
    agreement, engagement, partner = await _agreement(session, current, agreement_id)
    if agreement.status != "approved":
        raise AppError(
            409, "wrong_status", "Approve the agreement before uploading the countersigned copy."
        )
    document = await session.get(PartnerDocument, document_id)
    if (
        document is None
        or document.partner_id != partner.id
        or document.kind != "agreement_countersigned"
    ):
        raise not_found("Upload")
    await partner_service.confirm_upload(session, partner, document_id, drive_file_id)
    now = _now()
    agreement.status, agreement.countersigned_doc_id = "active", document.id
    agreement.countersigned_by_user_id = current.user.id
    await partner_service._set_annex_status(
        session,
        agreement.id,
        "active",
        effective_from=now,  # noqa: SLF001
        countersigned_doc_id=document.id,
    )
    engagement.status, engagement.activated_at = "active", now
    if partner.approved_at is None:
        partner.approved_at, partner.approved_by_user_id = now, current.user.id
    await referral_service.ensure_code(session, partner)
    partner_service.refresh_status(
        partner, await partner_service.engagements_of(session, partner.id)
    )
    _audit(
        session,
        current,
        request,
        "partner_agreement",
        agreement.id,
        "agreement_countersigned",
        reference=[None, agreement.reference],
    )
    await _tell_partner(
        session,
        partner,
        "partner_active",
        "Your TEG partnership is active",
        [
            f"Good news: your {ENGAGEMENT_LABEL[engagement.engagement_type]} agreement "
            f"({agreement.reference}) "
            "has been countersigned by TEG and is now active.",
            "You can download the executed agreement from the Documents section "
            "of the Partner Portal.",
        ],
    )
    await session.commit()


async def set_partner_status(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    partner_id: uuid.UUID,
    action: str,
    reason: str | None,
    clients: str | None = None,
) -> Partner:
    """Suspend, reactivate or terminate a partner (terminated ones are kept for audit)."""
    partner = await _partner(session, current, partner_id)
    before = partner.status
    if action == "terminate":
        await terminate(session, request, current, partner, reason, clients)
        return partner
    if action == "suspend":
        if partner.status != "active":
            raise AppError(409, "wrong_status", "Only active partners can be suspended.")
        partner.status = "suspended"
    elif action == "activate":
        if partner.status != "suspended":
            raise AppError(409, "wrong_status", "Only suspended partners can be reactivated.")
        partner.status = "draft"  # recomputed from the engagements just below
        partner_service.refresh_status(
            partner, await partner_service.engagements_of(session, partner.id)
        )
    else:
        raise invalid("invalid_action", "Unknown action.")
    partner.status_reason = reason
    _audit(
        session,
        current,
        request,
        "partner",
        partner.id,
        f"partner_{action}",
        status=[before, partner.status],
        reason=[None, reason],
    )
    await session.commit()
    return partner


NOTICE_DAYS = 30
OPEN_AGREEMENT = ("pending_signature", "under_review", "changes_requested", "approved")
ENDED_ENGAGEMENT = ("rejected", "terminated")


async def terminate(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    partner: Partner,
    reason: str | None,
    clients: str | None,
) -> None:
    """End a partnership with 30 days' notice (Section 9 of the agreements). Super Admin only.

    Client registration stops at once (the partner is no longer active), unsigned
    agreements are closed, and the partner is emailed the notice with its end date.
    ``clients``: ``keep`` (they stay credited to the partner) or ``release`` (they go
    back to TEG now: the partner credit is removed from each lead).
    """
    if not current.is_super_admin:
        raise forbidden("Only a Super Admin can terminate a partnership.")
    if partner.status == "terminated":
        raise AppError(409, "wrong_status", "This partner is already terminated.")
    if clients not in ("keep", "release"):
        raise invalid("clients_choice", "Choose whether the partner's clients stay with them.")
    now = _now()
    before = partner.status
    partner.status, partner.status_reason = "terminated", reason
    partner.termination_notice_at = now
    partner.termination_effective_at = now + timedelta(days=NOTICE_DAYS)
    partner.terminated_by_user_id = current.user.id
    partner.termination_clients = clients

    engagements = await partner_service.engagements_of(session, partner.id)
    agreements = await partner_service.agreements_of(session, [e.id for e in engagements])
    closed = []
    for agreement in agreements:
        if agreement.status in OPEN_AGREEMENT:
            agreement.status = "terminated"
            await partner_service._set_annex_status(session, agreement.id, "terminated")  # noqa: SLF001
            closed.append(agreement.reference)
    references = sorted({a.reference for a in agreements if a.status in ("active", "terminated")})
    for engagement in engagements:
        if engagement.status not in ENDED_ENGAGEMENT and engagement.status != "active":
            engagement.status = "terminated"

    released = 0
    if clients == "release":
        leads = (
            await session.scalars(
                select(Lead).where(Lead.partner_id == partner.id, Lead.deleted_at.is_(None))
            )
        ).unique()
        for lead in leads:
            lead.partner_id = None
            lead.partner_engagement_id = None
            session.add(
                Activity(
                    organization_id=lead.organization_id,
                    lead_id=lead.id,
                    user_id=current.user.id,
                    type="partner_attribution_changed",
                    occurred_at=now,
                    notes=f"Partner {partner.code} terminated: client released to TEG",
                    meta={"from_partner": str(partner.id), "to_partner": None, "reason": reason},
                )
            )
            released += 1

    _audit(
        session,
        current,
        request,
        "partner",
        partner.id,
        "partner_terminate",
        status=[before, "terminated"],
        reason=[None, reason],
        effective=[None, partner.termination_effective_at.isoformat()],
        clients=[None, clients],
        released_clients=[None, released],
        closed_agreements=[None, closed],
    )
    ends = partner.termination_effective_at.strftime("%d %B %Y")
    refs = f" ({', '.join(references)})" if references else ""
    paragraphs = [
        f"This is formal notice from T E G Management Consultancy Co. LLC that your partnership "
        f"with TEG{refs} is terminated under Section 9 (Term and Termination) of your agreement, "
        f"with thirty (30) days' notice.",
        f"The partnership ends on {ends}. From today you can no longer register new clients in "
        "the Partner Portal, and any agreements not yet signed and countersigned are closed.",
    ]
    if clients == "keep":
        paragraphs.append(
            "Clients you have already registered remain credited to you, and referral fees "
            "already accrued remain payable as set out in your agreement."
        )
    else:
        paragraphs.append(
            "Referral fees already accrued and due as of the termination date remain payable as "
            "set out in your agreement."
        )
    paragraphs.append("If you have any questions, please contact TEG.")
    await _tell_partner(
        session,
        partner,
        "partner_termination_notice",
        "Notice of termination of your TEG partnership",
        paragraphs,
    )
    await session.commit()


async def staff_download(
    session: AsyncSession, request: Request, current: CurrentUser, document_id: uuid.UUID
) -> tuple[PartnerDocument, bytes]:
    """A partner file for staff (every download is audited)."""
    partner_id = await session.scalar(
        select(PartnerDocument.partner_id)
        .join(Partner, Partner.id == PartnerDocument.partner_id)
        .where(
            PartnerDocument.id == document_id, Partner.organization_id == current.organization_id
        )
    )
    if partner_id is None:
        raise not_found("Document")
    document, content = await partner_service.read_document(session, partner_id, document_id)
    _audit(
        session,
        current,
        request,
        "partner_document",
        document.id,
        "document_downloaded",
        file=[None, document.file_name],
    )
    await session.commit()
    return document, content


# --- Commission rates --------------------------------------------------------------------------


@dataclass
class RateIn:
    """A rate to set (``rate_type`` None clears it)."""

    program_id: uuid.UUID
    engagement_type: str
    rate_type: str | None
    rate_value: Decimal | None
    currency: str | None
    notes: str | None
    component: str = "commission"


COMPONENTS = ("commission", "professional_fee")


async def rates(
    session: AsyncSession, organization_id: uuid.UUID, partner_id: uuid.UUID | None
) -> list[CommissionRate]:
    """Active rates: standard ones (``partner_id`` None) or one partner's own."""
    query = select(CommissionRate).where(
        CommissionRate.organization_id == organization_id,
        CommissionRate.is_active.is_(True),
        CommissionRate.partner_id == partner_id
        if partner_id
        else CommissionRate.partner_id.is_(None),
    )
    return list((await session.scalars(query)).all())


async def set_rate(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    partner_id: uuid.UUID | None,
    body: RateIn,
) -> None:
    """Set or clear a standard rate, or one partner's own rate.

    History is kept: old rows are deactivated.

    A rate already copied into a signed Annex 1 never changes.
    """
    if body.engagement_type not in ENGAGEMENT_TYPES:
        raise invalid("invalid_engagement", "Unknown engagement type.")
    if body.component not in COMPONENTS:
        raise invalid("invalid_component", "Choose commission or professional/processing fee.")
    program = await session.scalar(
        select(Program).where(
            Program.id == body.program_id, Program.organization_id == current.organization_id
        )
    )
    if program is None:
        raise not_found("Programme")
    if partner_id:
        await _partner(session, current, partner_id)
    if body.rate_type == "tba" and not partner_id:
        body.rate_type = None  # a standard rate "to be agreed" is simply no rate
    if body.rate_type in ("none", "tba"):
        body.rate_value, body.currency = Decimal(0), None  # no commission / no fee, or to be agreed
    elif body.rate_type is not None:
        if (
            body.rate_type not in ("percent", "fixed")
            or body.rate_value is None
            or body.rate_value < 0
        ):
            raise invalid("invalid_rate", "Enter a percentage or a fixed amount (0 or more).")
        if body.rate_type == "percent" and body.rate_value > 100:
            raise invalid("invalid_rate", "A percentage can't be more than 100.")
        if body.rate_type == "fixed" and not (body.currency and len(body.currency.strip()) == 3):
            raise invalid("invalid_currency", "Choose the currency for a fixed amount.")
    existing = await session.scalar(
        select(CommissionRate).where(
            CommissionRate.organization_id == current.organization_id,
            CommissionRate.program_id == body.program_id,
            CommissionRate.engagement_type == body.engagement_type,
            CommissionRate.component == body.component,
            CommissionRate.is_active.is_(True),
            CommissionRate.partner_id == partner_id
            if partner_id
            else CommissionRate.partner_id.is_(None),
        )
    )
    before = None
    if existing is not None:
        before = {
            "rate_type": existing.rate_type,
            "rate_value": str(existing.rate_value),
            "currency": existing.currency,
        }
        existing.is_active = False
        await session.flush()
    after = None
    if body.rate_type is not None:
        session.add(
            CommissionRate(
                organization_id=current.organization_id,
                partner_id=partner_id,
                program_id=body.program_id,
                engagement_type=body.engagement_type,
                component=body.component,
                rate_type=body.rate_type,
                rate_value=body.rate_value,
                currency=body.currency.strip().upper()
                if body.rate_type == "fixed" and body.currency
                else None,
                notes=(body.notes or "").strip() or None,
                changed_by_user_id=current.user.id,
            )
        )
        after = {
            "rate_type": body.rate_type,
            "rate_value": str(body.rate_value),
            "currency": body.currency,
        }
    _audit(
        session,
        current,
        request,
        "commission_rate",
        partner_id or body.program_id,
        "partner_rate_set" if partner_id else "standard_rate_set",
        program=[None, program.name],
        engagement=[None, body.engagement_type],
        component=[None, body.component],
        rate=[before, after],
    )
    await session.commit()


# --- Templates -------------------------------------------------------------------------------


async def templates(session: AsyncSession, organization_id: uuid.UUID) -> list[AgreementTemplate]:
    """Every template version, newest first."""
    return list(
        (
            await session.scalars(
                select(AgreementTemplate)
                .where(AgreementTemplate.organization_id == organization_id)
                .order_by(AgreementTemplate.engagement_type, AgreementTemplate.version.desc())
            )
        ).all()
    )


async def new_template_version(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    engagement_type: str,
    title: str,
    clauses: list[dict[str, Any]],
) -> AgreementTemplate:
    """Save a new version, used for agreements generated from now on."""
    if engagement_type not in ENGAGEMENT_TYPES:
        raise invalid("invalid_engagement", "Unknown engagement type.")
    if not title.strip() or not clauses:
        raise invalid("template_empty", "Give the template a title and at least one clause.")
    cleaned = []
    for clause in clauses:
        text = str(clause.get("text") or "").strip()
        applies = clause.get("applies") or "always"
        heading = str(clause.get("heading") or "").strip()
        if not text and not heading:
            raise invalid("clause_empty", "Every clause needs a heading or text.")
        if applies not in agreement_pdf.APPLIES:
            raise invalid("invalid_applies", "A clause applies to always, company or individual.")
        cleaned.append(
            {"heading": str(clause.get("heading") or "").strip(), "applies": applies, "text": text}
        )
    latest = (
        await session.scalar(
            select(func.max(AgreementTemplate.version)).where(
                AgreementTemplate.organization_id == current.organization_id,
                AgreementTemplate.engagement_type == engagement_type,
            )
        )
        or 0
    )
    for older in (
        await session.scalars(
            select(AgreementTemplate).where(
                AgreementTemplate.organization_id == current.organization_id,
                AgreementTemplate.engagement_type == engagement_type,
            )
        )
    ).all():
        older.is_active = False
    template = AgreementTemplate(
        organization_id=current.organization_id,
        engagement_type=engagement_type,
        version=latest + 1,
        title=title.strip(),
        clauses=cleaned,
        is_active=True,
        created_by_user_id=current.user.id,
    )
    session.add(template)
    await session.flush()
    _audit(
        session,
        current,
        request,
        "agreement_template",
        template.id,
        "template_version_created",
        engagement=[None, engagement_type],
        version=[None, template.version],
    )
    await session.commit()
    return template


async def preview_template(
    session: AsyncSession, current: CurrentUser, template_id: uuid.UUID, partner_type: str
) -> bytes:
    """The template as a PDF with sample partner details."""
    template = await session.scalar(
        select(AgreementTemplate).where(
            AgreementTemplate.id == template_id,
            AgreementTemplate.organization_id == current.organization_id,
        )
    )
    if template is None:
        raise not_found("Template")
    company = partner_type != "individual"
    fields = {
        "partner_type": "Company" if company else "Individual",
        "legal_name": "Sample Advisory LLC" if company else "Sam Sample",
        "signatory_name": "Sam Sample",
        "contact_person_name": "Alex Example",
        "phone": "+971 50 000 0000",
        "email": "partner@example.com",
        "address": "Office 1, Business Bay, Dubai, United Arab Emirates",
        "programmes": "Sample programme A, Sample programme B",
        "reference": "TEG-B2B-0000-0000",
        "date": f"{_now():%d %B %Y}",
    }
    return agreement_pdf.render(
        agreement_pdf.AgreementData(
            title=template.title,
            reference="TEG-B2B-0000-0000 (PREVIEW)",
            version=0,
            generated_on=_now().date(),
            engagement_label=ENGAGEMENT_LABEL[template.engagement_type],
            engagement_type=template.engagement_type,
            partner_type="company" if company else "individual",
            fields=fields,
            clauses=template.clauses,
            annex=[
                agreement_pdf.AnnexRow(
                    "Sample programme A", "percent", Decimal("10"), None, "Example row"
                ),
                agreement_pdf.AnnexRow("Sample programme B", "fixed", Decimal("1500"), "USD", None),
            ],
        )
    )


# --- B2B settings ------------------------------------------------------------------------------


def settings_out(org: Organization) -> dict[str, Any]:
    """B2B settings plus which connections are set up (values of secrets are never shown)."""
    config = get_settings()
    return {
        **partner_service.b2b_settings(org),
        "drive_configured": bool(
            config.google_service_account_json and config.b2b_drive_root_folder_id
        ),
        "drive_root_folder_id": config.b2b_drive_root_folder_id,
        "email_configured": email_configured(),
        "email_from": config.partner_email_from,
        "portal_url": partner_email.web_link("/partner"),
    }


async def update_settings(
    session: AsyncSession, request: Request, current: CurrentUser, changes: dict[str, Any]
) -> Organization:
    """Change the protection window (months) or the file size limit (MB)."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    b2b = partner_service.b2b_settings(org)
    before = dict(b2b)
    if changes.get("protection_months") is not None:
        months = int(changes["protection_months"])
        if not 1 <= months <= 60:
            raise invalid("invalid_months", "Choose between 1 and 60 months.")
        b2b["protection_months"] = months
    if changes.get("max_file_mb") is not None:
        size = int(changes["max_file_mb"])
        if not 1 <= size <= 20:
            raise invalid("invalid_size", "Choose between 1 and 20 MB.")
        b2b["max_file_mb"] = size
    org.settings = {**(org.settings or {}), "b2b": b2b}
    flag_modified(org, "settings")
    _audit(
        session, current, request, "organization", org.id, "b2b_settings_update", b2b=[before, b2b]
    )
    await session.commit()
    return org


async def connection_check(session: AsyncSession, current: CurrentUser) -> dict[str, Any]:
    """Prove Drive and email work: create and delete a test folder and file, email the checker."""
    result: dict[str, Any] = {
        "drive_ok": False,
        "drive_detail": "",
        "email_ok": False,
        "email_detail": "",
    }
    try:
        drive = get_drive()
        folder = await drive.create_folder(
            f"_connection-check {_now():%Y-%m-%d %H%M%S}", drive.root_folder_id
        )
        file_id = await drive.upload_bytes(
            "check.txt", "text/plain", b"TEG CRM connection check", folder
        )
        assert (await drive.download(file_id)) == b"TEG CRM connection check"
        await drive.delete(file_id)
        await drive.delete(folder)
        result.update(
            drive_ok=True,
            drive_detail="Created, read and removed a test folder in the B2B root folder.",
        )
    except (DriveError, AssertionError) as exc:
        result["drive_detail"] = str(exc) or "Drive did not return the test file."
    to = current.user.email
    if not to:
        result["email_detail"] = (
            "Add an email address to your account (My Account) to receive the test email."
        )
    else:
        ok = await partner_email.send(
            session,
            organization_id=current.organization_id,
            to=to,
            template="b2b_connection_check",
            subject="TEG CRM: partner email check",
            paragraphs=["This is a test from TEG CRM. Partner emails are working."],
        )
        result.update(
            email_ok=ok,
            email_detail=f"Sent to {to}."
            if ok
            else "The email could not be sent; see the email log.",
        )
        await session.commit()
    return result
