"""Annex 1 amendments and the partner's Commissions tab (B2B phase B3).

Adding programmes after signing, or changing a partner's rate, never re-issues the
agreement: a new Annex 1 version (2, 3, ...) carries the full commission table now in
force. It is signed by the partner, reviewed and countersigned by TEG like the
agreement, and takes effect when countersigned; the previous version is superseded.
"""

import hashlib
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, invalid, not_found
from app.integrations.drive import DriveError, get_drive
from app.models.configuration import Program
from app.models.organization import Organization
from app.models.partners import (
    ENGAGEMENT_LABEL,
    AgreementAnnex,
    AgreementCommission,
    AgreementTemplate,
    Partner,
    PartnerAgreement,
    PartnerDocument,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.repositories.audit_repository import add_audit_log
from app.services import agreement_pdf, partner_email, partner_service
from app.services.access import CurrentUser
from app.services.partner_auth_service import PartnerContext
from app.services.partner_service import UploadTicket

PENDING = ("pending_signature", "under_review", "changes_requested", "approved")
REASON_LABEL = {
    "original": "Original",
    "programmes_added": "Programmes added",
    "rate_changed": "Rates changed",
}


def _now() -> datetime:
    return datetime.now(UTC)


async def _rows(
    session: AsyncSession, annex_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[AgreementCommission]]:
    out: dict[uuid.UUID, list[AgreementCommission]] = {a: [] for a in annex_ids}
    if annex_ids:
        rows = await session.scalars(
            select(AgreementCommission)
            .where(AgreementCommission.annex_id.in_(annex_ids))
            .order_by(AgreementCommission.program_name)
        )
        for row in rows.all():
            out[row.annex_id].append(row)
    return out


def _row_out(row: AgreementCommission) -> dict[str, Any]:
    return {
        "program_name": row.program_name,
        "rate_type": row.rate_type,
        "rate_value": row.rate_value,
        "currency": row.currency,
        "notes": row.notes,
    }


def _annex_out(annex: AgreementAnnex, rows: list[AgreementCommission]) -> dict[str, Any]:
    return {
        "id": annex.id,
        "version": annex.version,
        "reason": annex.reason,
        "reason_label": REASON_LABEL.get(annex.reason, annex.reason),
        "status": annex.status,
        "effective_from": annex.effective_from,
        "created_at": annex.created_at,
        "generated_doc_id": annex.generated_doc_id,
        "signed_doc_id": annex.signed_doc_id,
        "countersigned_doc_id": annex.countersigned_doc_id,
        "rows": [_row_out(r) for r in rows],
    }


async def annexes_of(session: AsyncSession, agreement_id: uuid.UUID) -> list[AgreementAnnex]:
    """Every Annex 1 version of an agreement, newest first."""
    return list(
        (
            await session.scalars(
                select(AgreementAnnex)
                .where(AgreementAnnex.agreement_id == agreement_id)
                .order_by(AgreementAnnex.version.desc())
            )
        ).all()
    )


async def _active_agreement(
    session: AsyncSession, engagement: PartnerEngagement
) -> PartnerAgreement | None:
    return await session.scalar(
        select(PartnerAgreement).where(
            PartnerAgreement.engagement_id == engagement.id, PartnerAgreement.status == "active"
        )
    )


async def commissions(session: AsyncSession, context: PartnerContext) -> list[dict[str, Any]]:
    """The Commissions tab: per active engagement, the Annex 1 in force and every version."""
    out = []
    for engagement in await partner_service.engagements_of(session, context.partner_id):
        agreement = await _active_agreement(session, engagement)
        if agreement is None:
            continue
        annexes = await annexes_of(session, agreement.id)
        rows = await _rows(session, [a.id for a in annexes])
        in_force = next((a for a in annexes if a.status == "active"), None)
        out.append(
            {
                "engagement_id": engagement.id,
                "engagement_type": engagement.engagement_type,
                "agreement_id": agreement.id,
                "reference": agreement.reference,
                "in_force": _annex_out(in_force, rows[in_force.id]) if in_force else None,
                "versions": [_annex_out(a, rows[a.id]) for a in annexes],
                "pending": next(
                    (_annex_out(a, rows[a.id]) for a in annexes if a.status in PENDING), None
                ),
                "programmes": [
                    {"id": p.id, "name": p.name}
                    for p in (await partner_service.programmes_of(session, [engagement.id]))[
                        engagement.id
                    ]
                ],
            }
        )
    return out


# --- Issuing an amendment ----------------------------------------------------------------------


async def _issue(
    session: AsyncSession,
    partner: Partner,
    engagement: PartnerEngagement,
    agreement: PartnerAgreement,
    programmes: list[Program],
    reason: str,
    uploader: dict[str, uuid.UUID | None],
) -> AgreementAnnex:
    """A new Annex 1 version with the full table now in force, as a PDF in Drive."""
    pending = await session.scalar(
        select(AgreementAnnex.id).where(
            AgreementAnnex.agreement_id == agreement.id, AgreementAnnex.status.in_(PENDING)
        )
    )
    if pending:
        raise AppError(
            409,
            "amendment_pending",
            "An Annex 1 amendment is already in progress for this agreement.",
        )
    version = (
        await session.scalar(
            select(func.max(AgreementAnnex.version)).where(
                AgreementAnnex.agreement_id == agreement.id
            )
        )
        or 1
    ) + 1
    org = await session.get(Organization, partner.organization_id)
    template = await session.get(AgreementTemplate, agreement.template_id)
    assert org is not None and template is not None
    rows = []
    for program in sorted(programmes, key=lambda p: p.name.lower()):
        rate = await partner_service._rate_for(
            session, partner, program.id, engagement.engagement_type
        )  # noqa: SLF001
        rows.append(
            agreement_pdf.AnnexRow(
                program.name,
                rate.rate_type if rate else None,
                rate.rate_value if rate else None,
                rate.currency if rate else None,
                rate.notes if rate else None,
            )
        )
    now = _now()
    pdf = agreement_pdf.render(
        agreement_pdf.AgreementData(
            title=template.title,
            reference=agreement.reference,
            version=agreement.version,
            generated_on=now.date(),
            engagement_label=ENGAGEMENT_LABEL[engagement.engagement_type],
            partner_type=partner.partner_type or "company",
            fields=partner_service.partner_fields(partner, programmes, agreement.reference, now),
            clauses=template.clauses,
            annex=rows,
            annex_version=version,
            include_agreement=False,
            engagement_type=engagement.engagement_type,
        )
    )
    folder = await partner_service.folder_for(session, partner, "annex_generated")
    name = f"{agreement.reference}_Annex1_v{version}.pdf"
    try:
        file_id = await get_drive().upload_bytes(name, "application/pdf", pdf, folder)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    document = PartnerDocument(
        organization_id=partner.organization_id,
        partner_id=partner.id,
        kind="annex_generated",
        drive_file_id=file_id,
        file_name=name,
        mime_type="application/pdf",
        size_bytes=len(pdf),
        sha256=hashlib.sha256(pdf).hexdigest(),
        status="stored",
        uploaded_by_partner_user_id=uploader.get("partner_user"),
        uploaded_by_user_id=uploader.get("user"),
    )
    session.add(document)
    await session.flush()
    annex = AgreementAnnex(
        organization_id=partner.organization_id,
        agreement_id=agreement.id,
        version=version,
        reason=reason,
        generated_doc_id=document.id,
        status="pending_signature",
    )
    session.add(annex)
    await session.flush()
    for program, row in zip(sorted(programmes, key=lambda p: p.name.lower()), rows, strict=True):
        session.add(
            AgreementCommission(
                annex_id=annex.id,
                program_id=program.id,
                program_name=program.name,
                rate_type=row.rate_type,
                rate_value=Decimal(row.rate_value) if row.rate_value is not None else None,
                currency=row.currency,
                notes=row.notes,
            )
        )
    return annex


async def request_programmes(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    engagement_id: uuid.UUID,
    program_ids: list[uuid.UUID],
) -> AgreementAnnex:
    """The partner asks for more programmes: an Annex 1 amendment to sign."""
    partner = context.partner
    if partner.status != "active":
        raise AppError(
            403, "partner_not_active", "Your partnership must be active to add programmes."
        )
    engagement = await session.scalar(
        select(PartnerEngagement).where(
            PartnerEngagement.id == engagement_id, PartnerEngagement.partner_id == partner.id
        )
    )
    if engagement is None or engagement.status != "active":
        raise not_found("Engagement")
    agreement = await _active_agreement(session, engagement)
    if agreement is None:
        raise not_found("Agreement")
    offered = {
        p.id: p for p in await partner_service.active_programs(session, partner.organization_id)
    }
    current = (await partner_service.programmes_of(session, [engagement.id]))[engagement.id]
    current_ids = {p.id for p in current}
    wanted = [uuid.UUID(str(p)) for p in program_ids]
    new = [offered[p] for p in dict.fromkeys(wanted) if p in offered and p not in current_ids]
    if not new or len(new) != len(set(wanted) - current_ids):
        raise invalid("invalid_programme", "Choose programmes you don't have yet.")
    annex = await _issue(
        session,
        partner,
        engagement,
        agreement,
        current + new,
        "programmes_added",
        {"partner_user": context.user.id},
    )
    add_audit_log(
        session,
        organization_id=partner.organization_id,
        actor_user_id=None,
        entity_type="agreement_annex",
        entity_id=annex.id,
        action="annex_requested",
        changes={"added": [None, [p.name for p in new]]},
        request=request,
    )
    await session.commit()
    return annex


async def issue_rate_amendment(
    session: AsyncSession, request: Request, current: CurrentUser, agreement_id: uuid.UUID
) -> AgreementAnnex:
    """TEG issues a new Annex 1 with the rates now in force (after changing a partner's rate)."""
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
    agreement, engagement, partner = row
    if agreement.status != "active" or partner.status != "active":
        raise AppError(
            409, "wrong_status", "Amendments are issued for active agreements of active partners."
        )
    programmes = (await partner_service.programmes_of(session, [engagement.id]))[engagement.id]
    annex = await _issue(
        session,
        partner,
        engagement,
        agreement,
        programmes,
        "rate_changed",
        {"user": current.user.id},
    )
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="agreement_annex",
        entity_id=annex.id,
        action="annex_issued",
        changes={"reference": [None, agreement.reference], "version": [None, annex.version]},
        request=request,
    )
    await _tell(
        session,
        partner,
        "Your Annex 1 has been updated",
        [
            f"TEG has issued Annex 1 version {annex.version} for your agreement "
            f"{agreement.reference} "
            "with the commission terms now in force.",
            "Please download it from the Commissions tab, sign it and upload the signed copy.",
        ],
    )
    await session.commit()
    return annex


async def _tell(
    session: AsyncSession, partner: Partner, subject: str, paragraphs: list[str]
) -> None:
    from app.services.b2b_service import login_email

    to = await login_email(session, partner.id)
    if to:
        await partner_email.send(
            session,
            organization_id=partner.organization_id,
            to=to,
            template="partner_annex",
            subject=subject,
            paragraphs=paragraphs,
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )


# --- Partner signs ---------------------------------------------------------------------------


async def _partner_annex(
    session: AsyncSession, partner_id: uuid.UUID, annex_id: uuid.UUID
) -> tuple[AgreementAnnex, PartnerAgreement]:
    row = (
        await session.execute(
            select(AgreementAnnex, PartnerAgreement)
            .join(PartnerAgreement, PartnerAgreement.id == AgreementAnnex.agreement_id)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .where(AgreementAnnex.id == annex_id, PartnerEngagement.partner_id == partner_id)
        )
    ).first()
    if row is None or row[0].version < 2:
        raise not_found("Annex")
    return row[0], row[1]


async def start_signed_upload(
    session: AsyncSession,
    request: Request,
    context: PartnerContext,
    annex_id: uuid.UUID,
    mime_type: str,
    size_bytes: int,
) -> UploadTicket:
    """Open the upload for the partner's signed Annex 1 amendment."""
    annex, agreement = await _partner_annex(session, context.partner_id, annex_id)
    if annex.status not in ("pending_signature", "changes_requested"):
        raise AppError(409, "not_editable", "This annex is already with TEG.")
    return await partner_service.start_upload(
        session,
        request,
        context.partner,
        kind="annex_signed",
        mime_type=mime_type,
        size_bytes=size_bytes,
        agreement=agreement,
        partner_user_id=context.user.id,
        staff_user_id=None,
        annex_version=annex.version,
    )


async def complete_signed_upload(
    session: AsyncSession,
    context: PartnerContext,
    annex_id: uuid.UUID,
    document_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """Record the signed annex; it goes to TEG for review."""
    annex, _agreement = await _partner_annex(session, context.partner_id, annex_id)
    if annex.status not in ("pending_signature", "changes_requested"):
        raise AppError(409, "not_editable", "This annex is already with TEG.")
    document = await partner_service.confirm_upload(
        session, context.partner, document_id, drive_file_id
    )
    if document.kind != "annex_signed":
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    annex.signed_doc_id, annex.status = document.id, "under_review"
    await session.commit()


# --- TEG reviews -------------------------------------------------------------------------------


async def _staff_annex(
    session: AsyncSession, current: CurrentUser, annex_id: uuid.UUID
) -> tuple[AgreementAnnex, PartnerAgreement, PartnerEngagement, Partner]:
    row = (
        await session.execute(
            select(AgreementAnnex, PartnerAgreement, PartnerEngagement, Partner)
            .join(PartnerAgreement, PartnerAgreement.id == AgreementAnnex.agreement_id)
            .join(PartnerEngagement, PartnerEngagement.id == PartnerAgreement.engagement_id)
            .join(Partner, Partner.id == PartnerEngagement.partner_id)
            .where(
                AgreementAnnex.id == annex_id, Partner.organization_id == current.organization_id
            )
        )
    ).first()
    if row is None or row[0].version < 2:
        raise not_found("Annex")
    return row[0], row[1], row[2], row[3]


async def review(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    annex_id: uuid.UUID,
    action: str,
    reason: str | None,
) -> None:
    """Approve, send back (reason) or reject (reason) a signed amendment."""
    annex, agreement, _engagement, partner = await _staff_annex(session, current, annex_id)
    if action == "approve":
        if annex.status != "under_review":
            raise AppError(409, "wrong_status", "Only annexes under review can be approved.")
        annex.status = "approved"
    elif action in ("request_changes", "reject"):
        if annex.status not in ("under_review", "approved") and not (
            action == "reject" and annex.status in ("pending_signature", "changes_requested")
        ):
            raise AppError(409, "wrong_status", "This annex can't be changed now.")
        if not reason or len(reason.strip()) < 3:
            raise invalid("reason_required", "Please give a reason.")
        annex.status = "changes_requested" if action == "request_changes" else "rejected"
        await _tell(
            session,
            partner,
            "TEG has asked for changes to your Annex 1"
            if action == "request_changes"
            else "Your Annex 1 amendment",
            [f"About Annex 1 version {annex.version} of {agreement.reference}:", reason.strip()],
        )
    else:
        raise invalid("invalid_action", "Unknown action.")
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="agreement_annex",
        entity_id=annex.id,
        action=f"annex_{action}",
        changes={"reason": [None, reason]} if reason else None,
        request=request,
    )
    await session.commit()


async def countersign_upload(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    annex_id: uuid.UUID,
    size_bytes: int,
) -> UploadTicket:
    """Open the upload for TEG's countersigned amendment."""
    annex, agreement, _engagement, partner = await _staff_annex(session, current, annex_id)
    if annex.status != "approved":
        raise AppError(
            409, "wrong_status", "Approve the annex before uploading the countersigned copy."
        )
    return await partner_service.start_upload(
        session,
        request,
        partner,
        kind="annex_countersigned",
        mime_type="application/pdf",
        size_bytes=size_bytes,
        agreement=agreement,
        partner_user_id=None,
        staff_user_id=current.user.id,
        annex_version=annex.version,
    )


async def countersign_complete(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    annex_id: uuid.UUID,
    document_id: uuid.UUID,
    drive_file_id: str,
) -> None:
    """The amendment takes effect: earlier versions are superseded, new programmes added."""
    annex, agreement, engagement, partner = await _staff_annex(session, current, annex_id)
    if annex.status != "approved":
        raise AppError(
            409, "wrong_status", "Approve the annex before uploading the countersigned copy."
        )
    document = await partner_service.confirm_upload(session, partner, document_id, drive_file_id)
    if document.kind != "annex_countersigned":
        raise invalid("upload_mismatch", "The uploaded file doesn't match. Please upload it again.")
    now = _now()
    for older in await annexes_of(session, agreement.id):
        if older.id != annex.id and older.status == "active":
            older.status = "superseded"
    annex.status, annex.effective_from, annex.countersigned_doc_id = "active", now, document.id
    added = []
    current_ids = set(
        (
            await session.scalars(
                select(PartnerEngagementProgram.program_id).where(
                    PartnerEngagementProgram.engagement_id == engagement.id
                )
            )
        ).all()
    )
    for row in (await _rows(session, [annex.id]))[annex.id]:
        if row.program_id not in current_ids:
            session.add(
                PartnerEngagementProgram(
                    engagement_id=engagement.id,
                    program_id=row.program_id,
                    added_by_annex_id=annex.id,
                )
            )
            added.append(row.program_name)
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="agreement_annex",
        entity_id=annex.id,
        action="annex_countersigned",
        changes={"added_programmes": [None, added]},
        request=request,
    )
    paragraphs = [
        f"Annex 1 version {annex.version} of your agreement {agreement.reference} has been "
        "countersigned by TEG and is now in force."
    ]
    if added:
        paragraphs.append("You can now register clients for: " + ", ".join(added) + ".")
    await _tell(session, partner, "Your Annex 1 amendment is in force", paragraphs)
    await session.commit()


async def staff_annexes(
    session: AsyncSession, agreement_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Amendments (version 2 and later) per agreement, for the staff profile."""
    out: dict[uuid.UUID, list[dict[str, Any]]] = {a: [] for a in agreement_ids}
    if not agreement_ids:
        return out
    annexes = list(
        (
            await session.scalars(
                select(AgreementAnnex)
                .where(AgreementAnnex.agreement_id.in_(agreement_ids), AgreementAnnex.version > 1)
                .order_by(AgreementAnnex.version.desc())
            )
        ).all()
    )
    rows = await _rows(session, [a.id for a in annexes])
    for annex in annexes:
        out[annex.agreement_id].append(_annex_out(annex, rows[annex.id]))
    return out
