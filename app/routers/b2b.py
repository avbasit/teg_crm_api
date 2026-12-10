"""`/b2b` and `/settings/b2b-*`: TEG staff pages for the B2B channel.

Rights come from the menu grid (b2b.applications, b2b.partners, settings.b2b_templates,
settings.b2b_commissions, settings.b2b); only Super Admin, Administrator and
Partnerships Manager hold them.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status

from app.core.database import DbSession
from app.core.errors import forbidden, invalid
from app.dependencies import CurrentUserDep, RequirePermission
from app.models.organization import Organization
from app.models.partners import CommissionRate
from app.routers.partner import (
    ERRORS,
    build_application,
    file_response,
    part_response,
    relay_chunk,
    ticket_out,
)
from app.schemas.partners import (
    ApplicationRow,
    ApplyReferralIn,
    ApplyReferralOut,
    B2BSettingsOut,
    B2BSettingsUpdate,
    BankDetailsIn,
    ClaimOut,
    ClaimResolve,
    ConnectionCheckOut,
    CountersignComplete,
    CountersignStart,
    DocumentRequestIn,
    DriveRelayOut,
    MarketingUploadComplete,
    MarketingUploadStart,
    MilestoneIn,
    NoteIn,
    OptionalReasonIn,
    PartnerPage,
    PartnerPanelOut,
    PartnerProfileOut,
    PartnerProgramOut,
    PartnerRow,
    PartnerStatusIn,
    RateIn,
    RateOut,
    RatesOut,
    ReasonIn,
    ReferralCodeIn,
    ReferralLookupOut,
    SharedUpdateIn,
    StaffClientPage,
    StaffClientRow,
    StaffMarketingOut,
    TemplateIn,
    TemplateOut,
    UploadTicketOut,
)
from app.services import (
    annex_service,
    b2b_service,
    partner_bank_service,
    partner_client_service,
    partner_marketing_service,
    partner_service,
    partner_tracking_service,
    referral_service,
)

router = APIRouter(tags=["b2b"])


def _rate_out(rate: CommissionRate) -> RateOut:
    return RateOut.model_validate(rate, from_attributes=True)


# --- Applications ------------------------------------------------------------------------------


@router.get(
    "/b2b/applications",
    response_model=list[ApplicationRow],
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "view")],
    summary="Applications queue",
)
async def applications(
    current: CurrentUserDep,
    session: DbSession,
    status_filter: Literal["under_review", "approved", "changes_requested"] | None = Query(
        default=None, alias="status"
    ),
) -> list[ApplicationRow]:
    """Agreements under review, approved (to countersign) and sent back for changes."""
    return [
        ApplicationRow.model_validate(r)
        for r in await b2b_service.list_applications(session, current, status_filter)
    ]


@router.post(
    "/b2b/agreements/{agreement_id}/approve",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Approve an agreement",
)
async def approve(
    agreement_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Signature and reference are right: the agreement waits for TEG's countersigned copy."""
    await b2b_service.approve(session, request, current, agreement_id, body.note)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/b2b/agreements/{agreement_id}/request-changes",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Request changes",
)
async def request_changes(
    agreement_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Send it back to the partner with a reason (emailed to them)."""
    await b2b_service.request_changes(session, request, current, agreement_id, body.reason.strip())
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/b2b/agreements/{agreement_id}/reject",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Reject an agreement",
)
async def reject(
    agreement_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Turn the agreement down with a reason (emailed to the partner)."""
    await b2b_service.reject(session, request, current, agreement_id, body.reason.strip())
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/b2b/agreements/{agreement_id}/countersign-upload",
    response_model=UploadTicketOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Start countersigned upload",
)
async def countersign_upload(
    agreement_id: uuid.UUID,
    body: CountersignStart,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> UploadTicketOut:
    """Announce TEG's countersigned PDF; the browser sends it straight to Google Drive."""
    ticket = await b2b_service.countersign_upload(
        session, request, current, agreement_id, body.mime_type, body.size_bytes
    )
    return ticket_out(ticket)


@router.post(
    "/b2b/agreements/{agreement_id}/countersigned",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Finish countersigned upload",
)
async def countersigned(
    agreement_id: uuid.UUID,
    body: CountersignComplete,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Record the executed copy: agreement and partner become Active (partner emailed)."""
    await b2b_service.countersign_complete(
        session, request, current, agreement_id, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Partners ----------------------------------------------------------------------------------


@router.get(
    "/b2b/partners",
    response_model=PartnerPage,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.partners", "view")],
    summary="Partners",
)
async def partners(
    current: CurrentUserDep,
    session: DbSession,
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> PartnerPage:
    """Every partner, newest first."""
    items, total = await b2b_service.list_partners(
        session, current, status_filter, search, limit, offset
    )
    return PartnerPage(items=[PartnerRow.model_validate(i) for i in items], total=total)


async def _profile(
    session: DbSession, current: CurrentUserDep, partner_id: uuid.UUID
) -> PartnerProfileOut:
    partner = await b2b_service._partner(session, current, partner_id)  # noqa: SLF001
    body = await build_application(
        session, partner, history=True, full_bank=partner_bank_service.sees_full(current)
    )
    rates = await b2b_service.rates(session, current.organization_id, partner.id)
    return PartnerProfileOut.model_validate(
        {
            **body,
            "id": partner.id,
            "login_email": await b2b_service.login_email(session, partner.id),
            "created_at": partner.created_at,
            "approved_at": partner.approved_at,
            "rates": [_rate_out(r) for r in rates],
        }
    )


@router.get(
    "/b2b/partners/{partner_id}",
    response_model=PartnerProfileOut,
    responses=ERRORS,
    summary="Partner profile",
)
async def partner(
    partner_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> PartnerProfileOut:
    """Details, files, engagements and every agreement version (Applications or Partners rights)."""
    if not (current.can("b2b.partners", "view") or current.can("b2b.applications", "view")):
        raise forbidden()
    return await _profile(session, current, partner_id)


@router.post(
    "/b2b/partners/{partner_id}/{action}",
    response_model=PartnerProfileOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.partners", "edit")],
    summary="Suspend, reactivate or terminate",
)
async def partner_status(
    partner_id: uuid.UUID,
    action: Literal["suspend", "activate", "terminate"],
    body: PartnerStatusIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> PartnerProfileOut:
    """Suspend an active partner, reactivate a suspended one, or terminate.

    A reason is required to suspend or terminate. Terminate is for Super Admins only: the
    partner is emailed 30 days' notice, client registration stops, unsigned agreements are
    closed, and `clients` decides whether their clients stay credited or go back to TEG.
    """
    reason = (body.note or "").strip() or None
    if action != "activate" and (not reason or len(reason) < 3):
        raise invalid("reason_required", "Please give a reason.")
    await b2b_service.set_partner_status(
        session, request, current, partner_id, action, reason, body.clients
    )
    return await _profile(session, current, partner_id)


@router.get(
    "/b2b/documents/{document_id}/file", responses=ERRORS, summary="Download a partner file"
)
async def download(
    document_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """A partner's KYC file or agreement (every download is audited)."""
    if not (current.can("b2b.partners", "view") or current.can("b2b.applications", "view")):
        raise forbidden()
    document, content = await b2b_service.staff_download(session, request, current, document_id)
    return file_response(document.file_name, document.mime_type, content)


@router.put(
    "/b2b/partners/{partner_id}/rates",
    response_model=PartnerProfileOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_commissions", "edit")],
    summary="Set a partner's own rate",
)
async def set_partner_rate(
    partner_id: uuid.UUID,
    body: RateIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> PartnerProfileOut:
    """Override the standard rate for this partner (clear it with `rate_type: null`).

    It applies to agreements generated from now on; signed annexes never change.
    """
    await b2b_service.set_rate(
        session, request, current, partner_id, b2b_service.RateIn(**body.model_dump())
    )
    return await _profile(session, current, partner_id)


# --- Settings: commissions, templates, B2B ---------------------------------------------------


@router.get(
    "/settings/b2b-commissions",
    response_model=RatesOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_commissions", "view")],
    summary="Standard rates",
)
async def standard_rates(current: CurrentUserDep, session: DbSession) -> RatesOut:
    """The standard rate per programme and engagement type."""
    programmes = await partner_service.active_programs(session, current.organization_id)
    rates = await b2b_service.rates(session, current.organization_id, None)
    return RatesOut(
        programmes=[PartnerProgramOut.model_validate(p) for p in programmes],
        rates=[_rate_out(r) for r in rates],
    )


@router.put(
    "/settings/b2b-commissions",
    response_model=RatesOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_commissions", "edit")],
    summary="Set a standard rate",
)
async def set_standard_rate(
    body: RateIn, request: Request, current: CurrentUserDep, session: DbSession
) -> RatesOut:
    """Set (or clear, with `rate_type: null`) the standard rate for a programme and type."""
    await b2b_service.set_rate(
        session, request, current, None, b2b_service.RateIn(**body.model_dump())
    )
    return await standard_rates(current, session)


@router.get(
    "/settings/b2b-templates",
    response_model=list[TemplateOut],
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_templates", "view")],
    summary="Agreement templates",
)
async def templates(current: CurrentUserDep, session: DbSession) -> list[TemplateOut]:
    """Every version of both templates, newest first."""
    return [
        TemplateOut.model_validate(t)
        for t in await b2b_service.templates(session, current.organization_id)
    ]


@router.post(
    "/settings/b2b-templates",
    response_model=TemplateOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_templates", "create")],
    summary="New template version",
)
async def new_template(
    body: TemplateIn, request: Request, current: CurrentUserDep, session: DbSession
) -> TemplateOut:
    """Save a new version; agreements generated from now on use it (signed ones never change)."""
    template = await b2b_service.new_template_version(
        session,
        request,
        current,
        body.engagement_type,
        body.title,
        [c.model_dump() for c in body.clauses],
    )
    return TemplateOut.model_validate(template)


@router.get(
    "/settings/b2b-templates/{template_id}/preview",
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_templates", "view")],
    summary="Preview a template",
)
async def preview(
    template_id: uuid.UUID,
    current: CurrentUserDep,
    session: DbSession,
    partner_type: Literal["company", "individual"] = "company",
) -> Response:
    """The template as a PDF with sample details."""
    pdf = await b2b_service.preview_template(session, current, template_id, partner_type)
    return file_response("agreement-preview.pdf", "application/pdf", pdf)


@router.get(
    "/settings/b2b",
    response_model=B2BSettingsOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b", "view")],
    summary="B2B settings",
)
async def b2b_settings(current: CurrentUserDep, session: DbSession) -> B2BSettingsOut:
    """Protection window, file limit, and whether Google Drive and email are set up."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    return B2BSettingsOut.model_validate(b2b_service.settings_out(org))


@router.patch(
    "/settings/b2b",
    response_model=B2BSettingsOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b", "edit")],
    summary="Change B2B settings",
)
async def update_b2b_settings(
    body: B2BSettingsUpdate, request: Request, current: CurrentUserDep, session: DbSession
) -> B2BSettingsOut:
    """Change the protection window or the file size limit."""
    org = await b2b_service.update_settings(
        session, request, current, body.model_dump(exclude_unset=True)
    )
    return B2BSettingsOut.model_validate(b2b_service.settings_out(org))


@router.post(
    "/settings/b2b/connection-check",
    response_model=ConnectionCheckOut,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b", "edit")],
    summary="Check Drive and email",
)
async def connection_check(current: CurrentUserDep, session: DbSession) -> ConnectionCheckOut:
    """Create and remove a test folder in the B2B Drive folder, and email you a test message."""
    return ConnectionCheckOut.model_validate(await b2b_service.connection_check(session, current))


# --- Partner clients and duplicate claims (phase B2) ---------------------------------------


@router.get(
    "/b2b/clients",
    response_model=StaffClientPage,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "view")],
    summary="Partner clients",
)
async def partner_clients(
    current: CurrentUserDep,
    session: DbSession,
    partner_id: uuid.UUID | None = None,
    program_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> StaffClientPage:
    """Every partner-registered lead (the Partnerships queue), newest first."""
    items, total = await partner_client_service.staff_clients(
        session,
        current,
        partner_id=partner_id,
        program_id=program_id,
        search=search,
        limit=limit,
        offset=offset,
    )
    return StaffClientPage(items=[StaffClientRow.model_validate(i) for i in items], total=total)


@router.get(
    "/b2b/duplicates",
    response_model=list[ClaimOut],
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.duplicates", "view")],
    summary="Duplicate claims",
)
async def duplicate_claims(
    current: CurrentUserDep,
    session: DbSession,
    state: Literal["pending", "resolved", "all"] = "pending",
) -> list[ClaimOut]:
    """Registrations that matched a client TEG or another partner already has."""
    return [
        ClaimOut.model_validate(c)
        for c in await partner_client_service.claims(session, current, state)
    ]


@router.post(
    "/b2b/duplicates/{registration_id}/resolve",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.duplicates", "edit")],
    summary="Resolve a claim",
)
async def resolve_claim(
    registration_id: uuid.UUID,
    body: ClaimResolve,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Confirm the first holder, or override (the claimant gets the client; reason required)."""
    await partner_client_service.resolve_claim(
        session, request, current, registration_id, body.action, body.reason
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Following partner clients (phase B3) --------------------------------------------------


@router.get(
    "/b2b/clients/{lead_id}/panel",
    response_model=PartnerPanelOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "view")],
    summary="Partner section of a lead",
)
async def client_panel(
    lead_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> PartnerPanelOut:
    """Milestone, what may follow, entries shared with the partner and document requests."""
    return PartnerPanelOut.model_validate(
        await partner_tracking_service.panel(session, current, lead_id)
    )


@router.post(
    "/b2b/clients/{lead_id}/milestone",
    response_model=PartnerPanelOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "edit")],
    summary="Set the partner milestone",
)
async def set_milestone(
    lead_id: uuid.UUID,
    body: MilestoneIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> PartnerPanelOut:
    """Move the client forward (a Super Admin may also correct it). The partner is emailed."""
    await partner_tracking_service.set_milestone(
        session, request, current, lead_id, body.milestone, body.message
    )
    return PartnerPanelOut.model_validate(
        await partner_tracking_service.panel(session, current, lead_id)
    )


@router.post(
    "/b2b/clients/{lead_id}/updates",
    response_model=PartnerPanelOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "edit")],
    summary="Share an update with the partner",
)
async def share_update(
    lead_id: uuid.UUID, body: SharedUpdateIn, current: CurrentUserDep, session: DbSession
) -> PartnerPanelOut:
    """A message the partner sees on the client's timeline (and by email)."""
    await partner_tracking_service.share_update(session, current, lead_id, body.message)
    return PartnerPanelOut.model_validate(
        await partner_tracking_service.panel(session, current, lead_id)
    )


@router.post(
    "/b2b/clients/{lead_id}/document-requests",
    response_model=PartnerPanelOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "edit")],
    summary="Request a document",
)
async def request_document(
    lead_id: uuid.UUID, body: DocumentRequestIn, current: CurrentUserDep, session: DbSession
) -> PartnerPanelOut:
    """Ask the partner for a document about this client (emailed to them)."""
    await partner_tracking_service.request_document(
        session, current, lead_id, body.title, body.note
    )
    return PartnerPanelOut.model_validate(
        await partner_tracking_service.panel(session, current, lead_id)
    )


@router.post(
    "/b2b/document-requests/{request_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.clients", "edit")],
    summary="Withdraw a document request",
)
async def cancel_request(
    request_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> Response:
    """Withdraw an open request."""
    await partner_tracking_service.cancel_request(session, current, request_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Annex 1 amendments (phase B3) -----------------------------------------------------------


@router.post(
    "/b2b/agreements/{agreement_id}/amendment",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("settings.b2b_commissions", "edit")],
    summary="Issue an Annex 1 amendment",
)
async def issue_amendment(
    agreement_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """A new Annex 1 with the rates now in force, for the partner to sign."""
    await annex_service.issue_rate_amendment(session, request, current, agreement_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/b2b/annexes/{annex_id}/countersign-upload",
    response_model=UploadTicketOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Start countersigned amendment upload",
)
async def annex_countersign_upload(
    annex_id: uuid.UUID,
    body: CountersignStart,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> UploadTicketOut:
    """TEG's countersigned amendment goes straight to Google Drive."""
    ticket = await annex_service.countersign_upload(
        session, request, current, annex_id, body.size_bytes
    )
    return ticket_out(ticket)


@router.post(
    "/b2b/annexes/{annex_id}/countersigned",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Finish countersigned amendment upload",
)
async def annex_countersigned(
    annex_id: uuid.UUID,
    body: CountersignComplete,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """The amendment takes effect; new programmes are added; the partner is emailed."""
    await annex_service.countersign_complete(
        session, request, current, annex_id, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Marketing material ------------------------------------------------------------------------


@router.get(
    "/b2b/marketing",
    response_model=StaffMarketingOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "view")],
    summary="Marketing material per programme",
)
async def marketing(current: CurrentUserDep, session: DbSession) -> StaffMarketingOut:
    """Every programme's flyers and process flow documents (Drive is checked every 5 min)."""
    return StaffMarketingOut.model_validate(
        await partner_marketing_service.staff_overview(session, current)
    )


@router.post(
    "/b2b/marketing/sync",
    response_model=StaffMarketingOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "edit")],
    summary="Check Drive now",
)
async def marketing_sync(current: CurrentUserDep, session: DbSession) -> StaffMarketingOut:
    """Pick up files added, changed or removed in the Drive folders right away."""
    return StaffMarketingOut.model_validate(
        await partner_marketing_service.staff_overview(session, current, force=True)
    )


@router.post(
    "/b2b/marketing/uploads",
    response_model=UploadTicketOut,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "create")],
    summary="Start a marketing material upload",
)
async def marketing_upload(
    body: MarketingUploadStart, request: Request, current: CurrentUserDep, session: DbSession
) -> UploadTicketOut:
    """Open a Drive upload in the programme's Flyers or Process flow folder."""
    ticket = await partner_marketing_service.start_upload(
        session,
        request,
        current,
        program_id=body.program_id,
        kind=body.kind,
        file_name=body.file_name,
        mime_type=body.mime_type,
        size_bytes=body.size_bytes,
    )
    return ticket_out(ticket)


@router.post(
    "/b2b/marketing/uploads/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "create")],
    summary="Finish a marketing material upload",
)
async def marketing_upload_complete(
    body: MarketingUploadComplete, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Check the PDF, publish it, and email partners who have that programme."""
    await partner_marketing_service.complete_upload(
        session, request, current, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/b2b/marketing/{material_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "delete")],
    summary="Withdraw marketing material",
)
async def marketing_remove(
    material_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> Response:
    """Partners stop seeing it; the file goes to the Drive bin (recoverable for 30 days)."""
    await partner_marketing_service.remove(session, request, current, material_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/b2b/marketing/{material_id}/file",
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.marketing", "view")],
    summary="Preview marketing material",
)
async def marketing_file(
    material_id: uuid.UUID,
    current: CurrentUserDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of the PDF (header ``X-Parts`` says how many there are)."""
    return part_response(
        await partner_marketing_service.staff_download(session, current, material_id, part)
    )


@router.put(
    "/b2b/drive-relay", response_model=DriveRelayOut, responses=ERRORS, include_in_schema=False
)
async def staff_drive_relay(
    request: Request,
    current: CurrentUserDep,
    start: Annotated[int, Query(ge=0)],
    total: Annotated[int, Query(gt=0)],
) -> DriveRelayOut:
    """Upload fallback for staff (marketing material, countersigned agreements)."""
    return await relay_chunk(request, start, total)


# --- Bank details and referral codes ----------------------------------------------------------


@router.put(
    "/b2b/partners/{partner_id}/bank-details",
    response_model=PartnerProfileOut,
    responses=ERRORS,
    summary="Change a partner's bank details (Super Admin)",
)
async def set_bank_details(
    partner_id: uuid.UUID,
    body: BankDetailsIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> PartnerProfileOut:
    """Only a Super Admin; the partner is emailed about the change."""
    await partner_bank_service.staff_set(session, request, current, partner_id, body.model_dump())
    return await _profile(session, current, partner_id)


@router.put(
    "/b2b/partners/{partner_id}/referral-code",
    response_model=PartnerProfileOut,
    responses=ERRORS,
    summary="Change a partner's referral code (Super Admin)",
)
async def set_referral_code(
    partner_id: uuid.UUID,
    body: ReferralCodeIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> PartnerProfileOut:
    """3 to 12 letters and digits, unique."""
    await referral_service.set_code(session, request, current, partner_id, body.code)
    return await _profile(session, current, partner_id)


@router.get(
    "/referral-codes/{code}",
    response_model=ReferralLookupOut,
    responses=ERRORS,
    dependencies=[RequirePermission("leads.all", "view")],
    summary="Look up a referral code",
)
async def lookup_referral_code(
    code: str, current: CurrentUserDep, session: DbSession
) -> ReferralLookupOut:
    """The active partner holding the code and the programmes it covers."""
    return ReferralLookupOut.model_validate(await referral_service.lookup(session, current, code))


@router.post(
    "/leads/{lead_id}/referral-code",
    response_model=ApplyReferralOut,
    responses=ERRORS,
    dependencies=[RequirePermission("leads.all", "edit")],
    summary="Credit a lead to the partner whose referral code the client quoted",
)
async def apply_referral_code(
    lead_id: uuid.UUID,
    body: ApplyReferralIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> ApplyReferralOut:
    """The partner gets the client, unless another partner already holds it (then a claim)."""
    return ApplyReferralOut.model_validate(
        await referral_service.apply_to_lead(
            session, request, current, lead_id, body.code, body.program_id
        )
    )


# Declared last: the specific /countersign-upload and /countersigned routes must match first.
@router.post(
    "/b2b/annexes/{annex_id}/{action}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=[RequirePermission("b2b.applications", "edit")],
    summary="Review an amendment",
)
async def review_annex(
    annex_id: uuid.UUID,
    action: Literal["approve", "request-changes", "reject"],
    body: OptionalReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> Response:
    """Approve, send back (reason) or reject (reason) a signed Annex 1 amendment."""
    await annex_service.review(
        session, request, current, annex_id, action.replace("-", "_"), body.reason
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
