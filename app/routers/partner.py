"""`/partner`: the B2B Partner Portal (sign-up, sign-in, the application and its files).

Partners use their own cookie (``teg_partner_session``) and only ever see their own record:
the partner always comes from the session, never from the request.
"""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import DbSession
from app.core.errors import AppError
from app.dependencies import PartnerDep
from app.integrations.drive import DriveError, FakeDrive, get_drive, is_upload_url
from app.models.organization import Organization
from app.models.partners import Partner
from app.schemas.common import ErrorResponse
from app.schemas.partners import (
    AgreementOut,
    AnnexOut,
    ApplicationOut,
    ApplicationUpdate,
    BankDetailsIn,
    CalculatorLinkOut,
    ClientRegister,
    CommissionRow,
    DocumentOut,
    DriveRelayOut,
    EmailIn,
    EngagementCommissions,
    EngagementOut,
    FileComplete,
    FileStart,
    GenerateIn,
    NotifyIn,
    PartnerClientDetail,
    PartnerClientOut,
    PartnerDashboard,
    PartnerLogin,
    PartnerMarketingOut,
    PartnerMe,
    PartnerProgramOut,
    PartnerSignup,
    ProgrammesRequest,
    ResetIn,
    TokenIn,
    UploadComplete,
    UploadStart,
    UploadTicketOut,
)
from app.schemas.processing_money import PartnerEarnings
from app.services import (
    annex_service,
    b2b_service,
    partner_auth_service,
    partner_bank_service,
    partner_calculator_service,
    partner_client_service,
    partner_marketing_service,
    partner_service,
    partner_tracking_service,
    processing_commission,
    processing_partner,
)
from app.services.partner_auth_service import PartnerContext
from app.services.partner_service import UploadTicket

router = APIRouter(prefix="/partner", tags=["partner portal"])
ERRORS = {code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 423, 429, 503)}


# --- Shared builders (also used by the staff pages) ---------------------------------------------


async def build_application(
    session: AsyncSession, partner: Partner, *, history: bool = False, full_bank: bool = True
) -> dict[str, object]:
    """The application as JSON-ready fields (partner portal and staff profile)."""
    org = await session.get(Organization, partner.organization_id)
    assert org is not None
    engagements = await partner_service.engagements_of(session, partner.id)
    programmes = await partner_service.programmes_of(session, [e.id for e in engagements])
    agreements = await partner_service.agreements_of(session, [e.id for e in engagements])
    documents = await partner_service.documents_of(session, partner.id)
    commissions = await b2b_service.annex_rows(session, [a.id for a in agreements])

    amendments = await annex_service.staff_annexes(session, [a.id for a in agreements])
    if not history:  # the partner sees only amendments signed by both parties
        amendments = {
            agreement_id: [a for a in annexes if a["countersigned_doc_id"]]
            for agreement_id, annexes in amendments.items()
        }

    def agreement_out(agreement: object) -> AgreementOut:
        out = AgreementOut.model_validate(agreement, from_attributes=True)
        out.amendments = [AnnexOut.model_validate(a) for a in amendments.get(out.id, [])]
        out.commissions = [
            CommissionRow.model_validate(c, from_attributes=True)
            for c in commissions.get(out.id, [])
        ]
        return out

    engagement_rows = []
    for engagement in engagements:
        current = partner_service.current_agreement(agreements, engagement.id)
        engagement_rows.append(
            EngagementOut(
                id=engagement.id,
                engagement_type=engagement.engagement_type,
                status=engagement.status,  # type: ignore[arg-type]
                activated_at=engagement.activated_at,
                programmes=[PartnerProgramOut.model_validate(p) for p in programmes[engagement.id]],
                agreement=agreement_out(current) if current else None,
                history=[
                    agreement_out(a)
                    for a in agreements
                    if a.engagement_id == engagement.id and a is not current
                ]
                if history
                else [],
            )
        )
    return {
        "code": partner.code,
        "status": partner.status,
        "status_reason": partner.status_reason,
        "partner_type": partner.partner_type,
        "legal_name": partner.legal_name,
        "signatory_name": partner.signatory_name,
        "contact_person_name": partner.contact_person_name,
        "contact_phone": partner.contact_phone_e164,
        "contact_email": partner.contact_email,
        "address": partner.address or {},
        "editable": partner.status in partner_service.EDITABLE,
        "missing": partner_service.missing_steps(partner, engagements, programmes, documents),
        "required_documents": list(partner_service.KYC_KINDS.get(partner.partner_type or "", ())),
        "documents": [
            DocumentOut.model_validate(d) for d in documents if history or d.replaced_at is None
        ],
        "engagements": engagement_rows,
        "programmes": [
            PartnerProgramOut.model_validate(p)
            for p in await partner_service.active_programs(session, partner.organization_id)
        ],
        "declaration_at": partner.declaration_at,
        "submitted_at": partner.submitted_at,
        "max_file_mb": int(partner_service.b2b_settings(org)["max_file_mb"]),
        "termination_effective_at": partner.termination_effective_at,
        "referral_code": partner.referral_code,
        "bank_details": partner_bank_service.out(partner, full=full_bank),
        "bank_details_at": partner.bank_details_at,
    }


def ticket_out(ticket: UploadTicket) -> UploadTicketOut:
    """The upload address; the local fake Drive is reached through the dev route below."""
    url = ticket.upload_url
    if url.startswith("fake-drive://"):
        url = f"{get_settings().api_prefix}/partner/dev-drive/{url.removeprefix('fake-drive://')}"
    return UploadTicketOut(document_id=ticket.document_id, upload_url=url)


def file_response(name: str, mime_type: str, content: bytes, *, inline: bool = True) -> Response:
    """A file download (never a Drive link)."""
    disposition = "inline" if inline else "attachment"
    return Response(
        content=content,
        media_type=mime_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# --- Sign-in -----------------------------------------------------------------------------------


def _set_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        settings.partner_cookie_name,
        token,
        max_age=settings.partner_session_max_days * 24 * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )


def _me(context: PartnerContext) -> PartnerMe:
    partner = context.partner
    return PartnerMe(
        email=context.user.email,
        partner_id=partner.id,
        code=partner.code,
        name=partner.legal_name,
        partner_type=partner.partner_type,
        status=partner.status,
    )  # type: ignore[arg-type]


@router.post(
    "/auth/signup",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Partner sign-up",
)
async def signup(body: PartnerSignup, request: Request, session: DbSession) -> Response:
    """Step 1: create the login and email a verification link (valid 48 hours)."""
    await partner_auth_service.signup(session, request, body.email, body.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/auth/verify-email", response_model=PartnerMe, responses=ERRORS, summary="Confirm email"
)
async def verify_email(
    body: TokenIn, request: Request, response: Response, session: DbSession
) -> PartnerMe:
    """Confirm the email from the link and sign in."""
    context, token = await partner_auth_service.verify_email(session, request, body.token)
    _set_cookie(response, token)
    return _me(context)


@router.post(
    "/auth/resend-verification",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Resend verification",
)
async def resend_verification(body: EmailIn, session: DbSession) -> Response:
    """Send the verification link again (always answers 204)."""
    await partner_auth_service.resend_verification(session, body.email)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/auth/login", response_model=PartnerMe, responses=ERRORS, summary="Partner sign-in")
async def login(
    body: PartnerLogin, request: Request, response: Response, session: DbSession
) -> PartnerMe:
    """Sign in with email and password (5 wrong tries lock the login for 15 minutes)."""
    context, token = await partner_auth_service.login(session, request, body.email, body.password)
    _set_cookie(response, token)
    return _me(context)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Partner sign-out")
async def logout(partner: PartnerDep, response: Response, session: DbSession) -> Response:
    """End the session."""
    await partner_auth_service.logout(session, partner)
    response.status_code = status.HTTP_204_NO_CONTENT
    response.delete_cookie(get_settings().partner_cookie_name, path="/")
    return response


@router.post(
    "/auth/forgot-password", status_code=status.HTTP_204_NO_CONTENT, summary="Forgot password"
)
async def forgot_password(body: EmailIn, session: DbSession) -> Response:
    """Email a reset link (always answers 204, so it can't be used to find accounts)."""
    await partner_auth_service.forgot_password(session, body.email)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/auth/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Reset password",
)
async def reset_password(body: ResetIn, request: Request, session: DbSession) -> Response:
    """Set a new password from the link; every session is signed out."""
    await partner_auth_service.reset_password(session, request, body.token, body.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/auth/me", response_model=PartnerMe, responses=ERRORS, summary="Signed-in partner")
async def me(partner: PartnerDep) -> PartnerMe:
    """Who is signed in to the Partner Portal."""
    return _me(partner)


@router.post(
    "/calculator-link",
    response_model=CalculatorLinkOut,
    responses=ERRORS,
    summary="Open the partner calculators",
)
async def calculator_link(
    request: Request, partner: PartnerDep, session: DbSession
) -> CalculatorLinkOut:
    """A 60-second signed link into the calculators, tied to this Portal session.

    Only for an active partner with an active engagement (the calculators check again).
    """
    url = await partner_calculator_service.calculator_link(session, request, partner)
    return CalculatorLinkOut(url=url)


# --- Application -------------------------------------------------------------------------------


@router.get(
    "/application", response_model=ApplicationOut, responses=ERRORS, summary="My application"
)
async def get_application(partner: PartnerDep, session: DbSession) -> ApplicationOut:
    """Everything in the application: details, files, engagements, agreements and what's missing."""
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


@router.put("/application", response_model=ApplicationOut, responses=ERRORS, summary="Save a step")
async def update_application(
    body: ApplicationUpdate, request: Request, partner: PartnerDep, session: DbSession
) -> ApplicationOut:
    """Save details, partner type or engagements. Changing anything replaces unsigned agreements."""
    changes = body.model_dump(exclude_unset=True)
    await partner_service.update_application(session, request, partner, changes)
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


@router.post(
    "/uploads", response_model=UploadTicketOut, responses=ERRORS, summary="Start an upload"
)
async def start_upload(
    body: UploadStart, request: Request, partner: PartnerDep, session: DbSession
) -> UploadTicketOut:
    """Announce a KYC file or a signed agreement.

    The browser then PUTs the file to `upload_url` (Google Drive) and calls
    `/uploads/{document_id}/complete` with the returned file `id`.
    """
    ticket = await partner_service.kyc_upload(
        session,
        request,
        partner,
        kind=body.kind,
        mime_type=body.mime_type,
        size_bytes=body.size_bytes,
        agreement_id=body.agreement_id,
    )
    return ticket_out(ticket)


@router.post(
    "/uploads/{document_id}/complete",
    response_model=ApplicationOut,
    responses=ERRORS,
    summary="Finish an upload",
)
async def complete_upload(
    document_id: uuid.UUID,
    body: UploadComplete,
    request: Request,
    partner: PartnerDep,
    session: DbSession,
) -> ApplicationOut:
    """Check and record the uploaded file."""
    await partner_service.complete_partner_upload(
        session, request, partner, document_id, body.drive_file_id, body.agreement_id
    )
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


@router.post(
    "/application/agreements",
    response_model=ApplicationOut,
    responses=ERRORS,
    summary="Generate agreements",
)
async def generate_agreements(
    body: GenerateIn, request: Request, partner: PartnerDep, session: DbSession
) -> ApplicationOut:
    """Step 6: confirm the declaration; one agreement PDF (with Annex 1) per engagement."""
    del body  # the declaration must be true (checked by the schema)
    await partner_service.generate_agreements(session, request, partner)
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


@router.post(
    "/application/submit", response_model=ApplicationOut, responses=ERRORS, summary="Send to TEG"
)
async def submit(
    request: Request, partner: PartnerDep, session: DbSession, body: dict[str, object] | None = None
) -> ApplicationOut:
    """Send the signed agreements to TEG for review."""
    del body
    await partner_service.submit(session, request, partner)
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


@router.get("/documents/{document_id}/file", responses=ERRORS, summary="Download my file")
async def download(document_id: uuid.UUID, partner: PartnerDep, session: DbSession) -> Response:
    """One of my files (KYC or agreement), served through the API."""
    document, content = await partner_service.read_document(
        session, partner.partner_id, document_id
    )
    return file_response(document.file_name, document.mime_type, content)


@router.put("/dev-drive/{upload_id}", include_in_schema=False)
async def dev_drive_upload(upload_id: str, request: Request) -> dict[str, object]:
    """Local development only: receives the browser's upload for the in-memory fake Drive."""
    drive = get_drive()
    if get_settings().app_env != "local" or not isinstance(drive, FakeDrive):
        raise AppError(404, "not_found", "Not found.")
    file = drive.receive(f"fake-drive://{upload_id}", await request.body())
    return {"id": file.id, "name": file.name, "mimeType": file.mime_type, "size": str(file.size)}


# --- Clients (phase B2) ------------------------------------------------------------------------


@router.get(
    "/clients", response_model=list[PartnerClientOut], responses=ERRORS, summary="My clients"
)
async def my_clients(partner: PartnerDep, session: DbSession) -> list[PartnerClientOut]:
    """Clients I registered, newest first."""
    rows = await partner_client_service.partner_clients(session, partner)
    return [PartnerClientOut.model_validate(r) for r in rows]


@router.post(
    "/clients",
    response_model=PartnerClientOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    summary="Register a client",
)
async def register_client(
    body: ClientRegister, request: Request, partner: PartnerDep, session: DbSession
) -> PartnerClientOut:
    """Register a client.

    `status` is `registered`, or `already_registered` when TEG already has this person
    (no details of the existing record are shared). 409 `already_yours` if you registered
    them before.
    """
    registration = await partner_client_service.register(
        session,
        request,
        partner,
        partner_client_service.ClientIn(
            full_name=body.full_name,
            phone=body.phone,
            email=body.email,
            nationality=body.nationality,
            residence_country=body.residence_country,
            program_id=body.program_id,
            engagement_id=body.engagement_id,
            budget=body.budget,
            notes=body.notes,
        ),
    )
    rows = await partner_client_service.partner_clients(session, partner)
    return PartnerClientOut.model_validate(next(r for r in rows if r["id"] == registration.id))


# --- Tracking, documents, commissions (phase B3) -----------------------------------------------


@router.get("/dashboard", response_model=PartnerDashboard, responses=ERRORS, summary="My dashboard")
async def dashboard(partner: PartnerDep, session: DbSession) -> PartnerDashboard:
    """Clients by milestone, open document requests and the latest updates from TEG."""
    return PartnerDashboard.model_validate(
        await partner_tracking_service.dashboard(session, partner)
    )


@router.get(
    "/clients/{registration_id}",
    response_model=PartnerClientDetail,
    responses=ERRORS,
    summary="One of my clients",
)
async def client_detail(
    registration_id: uuid.UUID, partner: PartnerDep, session: DbSession
) -> PartnerClientDetail:
    """Milestone, the updates TEG shared, and document requests."""
    detail = await partner_tracking_service.client_detail(session, partner, registration_id)
    return PartnerClientDetail.model_validate(detail)


@router.patch(
    "/clients/{registration_id}",
    response_model=PartnerClientDetail,
    responses=ERRORS,
    summary="Emails about a client",
)
async def client_notify(
    registration_id: uuid.UUID, body: NotifyIn, partner: PartnerDep, session: DbSession
) -> PartnerClientDetail:
    """Switch emails about this client on or off."""
    await partner_tracking_service.set_notify(session, partner, registration_id, body.notify)
    detail = await partner_tracking_service.client_detail(session, partner, registration_id)
    return PartnerClientDetail.model_validate(detail)


@router.post(
    "/requests/{request_id}/upload",
    response_model=UploadTicketOut,
    responses=ERRORS,
    summary="Start uploading a requested document",
)
async def request_upload(
    request_id: uuid.UUID,
    body: FileStart,
    request: Request,
    partner: PartnerDep,
    session: DbSession,
) -> UploadTicketOut:
    """The file goes straight to Google Drive (Clients/<client>/)."""
    ticket = await partner_tracking_service.start_request_upload(
        session, request, partner, request_id, body.mime_type, body.size_bytes
    )
    return ticket_out(ticket)


@router.post(
    "/requests/{request_id}/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Finish uploading a requested document",
)
async def request_complete(
    request_id: uuid.UUID, body: FileComplete, partner: PartnerDep, session: DbSession
) -> Response:
    """Record the document; the request is answered."""
    await partner_tracking_service.complete_request_upload(
        session, partner, request_id, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/commissions",
    response_model=list[EngagementCommissions],
    responses=ERRORS,
    summary="My commissions",
)
async def commissions(partner: PartnerDep, session: DbSession) -> list[EngagementCommissions]:
    """Annex 1 in force per engagement, with every version and any amendment in progress."""
    rows = await annex_service.commissions(session, partner)
    return [EngagementCommissions.model_validate(r) for r in rows]


@router.get(
    "/commissions/earned",
    response_model=PartnerEarnings,
    responses=ERRORS,
    summary="Commission earned on my clients",
)
async def commissions_earned(partner: PartnerDep, session: DbSession) -> PartnerEarnings:
    """Commission on each of your clients' TEG fee payments, with its status."""
    return await processing_commission.partner_earnings(session, partner.partner_id)


@router.post(
    "/engagements/{engagement_id}/programmes",
    response_model=list[EngagementCommissions],
    responses=ERRORS,
    summary="Request more programmes",
)
async def request_programmes(
    engagement_id: uuid.UUID,
    body: ProgrammesRequest,
    request: Request,
    partner: PartnerDep,
    session: DbSession,
) -> list[EngagementCommissions]:
    """Issues an Annex 1 amendment with the added programmes, for you to sign."""
    await annex_service.request_programmes(
        session, request, partner, engagement_id, body.program_ids
    )
    rows = await annex_service.commissions(session, partner)
    return [EngagementCommissions.model_validate(r) for r in rows]


@router.post(
    "/annexes/{annex_id}/upload",
    response_model=UploadTicketOut,
    responses=ERRORS,
    summary="Start uploading a signed amendment",
)
async def annex_upload(
    annex_id: uuid.UUID,
    body: FileStart,
    request: Request,
    partner: PartnerDep,
    session: DbSession,
) -> UploadTicketOut:
    """Upload the signed Annex 1 amendment (straight to Google Drive)."""
    ticket = await annex_service.start_signed_upload(
        session, request, partner, annex_id, body.mime_type, body.size_bytes
    )
    return ticket_out(ticket)


@router.post(
    "/annexes/{annex_id}/signed",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Finish uploading a signed amendment",
)
async def annex_signed(
    annex_id: uuid.UUID, body: FileComplete, partner: PartnerDep, session: DbSession
) -> Response:
    """Record the signed amendment; it goes to TEG for review."""
    await annex_service.complete_signed_upload(
        session, partner, annex_id, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Marketing material ------------------------------------------------------------------------


def part_response(part: partner_marketing_service.Part) -> Response:
    """One part of a file; the browser joins the parts (Vercel caps a response at ~4.5 MB)."""
    return Response(
        content=part.content,
        media_type="application/octet-stream",
        headers={
            "X-Parts": str(part.parts),
            "X-File-Name": quote(part.material.file_name),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/marketing", response_model=PartnerMarketingOut, responses=ERRORS, summary="Marketing material"
)
async def marketing(partner: PartnerDep, session: DbSession) -> PartnerMarketingOut:
    """Flyers and process flow documents for the programmes in my active agreements."""
    return PartnerMarketingOut.model_validate(
        await partner_marketing_service.partner_view(session, partner)
    )


@router.post(
    "/marketing/accept-terms",
    response_model=PartnerMarketingOut,
    responses=ERRORS,
    summary="Accept the marketing material terms",
)
async def accept_marketing_terms(partner: PartnerDep, session: DbSession) -> PartnerMarketingOut:
    """Record that I accept the usage terms (needed once before downloading)."""
    await partner_marketing_service.accept_terms(session, partner)
    return PartnerMarketingOut.model_validate(
        await partner_marketing_service.partner_view(session, partner)
    )


@router.get(
    "/marketing/{material_id}/file", responses=ERRORS, summary="Download marketing material"
)
async def marketing_file(
    material_id: uuid.UUID,
    partner: PartnerDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of the PDF (header ``X-Parts`` says how many there are)."""
    return part_response(
        await partner_marketing_service.partner_download(session, partner, material_id, part)
    )


# --- Upload relay ------------------------------------------------------------------------------

RELAY_MAX_BYTES = 4 * 1024 * 1024  # under Vercel's ~4.5 MB request cap


async def relay_chunk(request: Request, start: int, total: int) -> DriveRelayOut:
    """Pass one part of a browser upload on to its Google Drive session.

    The browser sends files straight to Google; when that is blocked (a firewall, a
    browser extension, a CORS failure) it falls back to sending parts through here. The
    session address must be a Google resumable-upload URL, so nothing else can be reached.
    """
    upload_url = request.headers.get("x-drive-upload-url", "")
    if not is_upload_url(upload_url):
        raise AppError(422, "invalid_upload_url", "That isn't a Google Drive upload address.")
    data = await request.body()
    if len(data) > RELAY_MAX_BYTES or start + len(data) > total:
        raise AppError(422, "chunk_too_large", "That part of the file is too large.")
    try:
        result = await get_drive().upload_chunk(upload_url, data, start, total)
    except DriveError as exc:
        raise partner_service.drive_unavailable(exc) from exc
    return DriveRelayOut(done=result.done, file_id=result.file_id, received=result.received)


@router.put("/drive-relay", response_model=DriveRelayOut, responses=ERRORS, include_in_schema=False)
async def partner_drive_relay(
    request: Request,
    partner: PartnerDep,
    start: Annotated[int, Query(ge=0)],
    total: Annotated[int, Query(gt=0)],
) -> DriveRelayOut:
    """Upload fallback for partners (see :func:`relay_chunk`)."""
    return await relay_chunk(request, start, total)


# --- Bank details --------------------------------------------------------------------------------


@router.put(
    "/bank-details", response_model=ApplicationOut, responses=ERRORS, summary="Add bank details"
)
async def add_bank_details(
    body: BankDetailsIn, request: Request, partner: PartnerDep, session: DbSession
) -> ApplicationOut:
    """Once, after activation; afterwards only TEG (a Super Admin) can change them."""
    await partner_bank_service.partner_set(session, request, partner, body.model_dump())
    return ApplicationOut.model_validate(await build_application(session, partner.partner))


# --- Files (Processing P7) ----------------------------------------------------------------------


@router.post(
    "/file-documents/{document_id}/upload",
    response_model=UploadTicketOut,
    responses=ERRORS,
    summary="Start uploading a checklist document",
)
async def file_document_upload(
    document_id: uuid.UUID,
    body: FileStart,
    request: Request,
    partner: PartnerDep,
    session: DbSession,
) -> UploadTicketOut:
    """The file goes straight to Google Drive, into the applicant's folder on the file."""
    ticket = await processing_partner.start_upload(
        session, request, partner, document_id, body.file_name, body.mime_type, body.size_bytes
    )
    return ticket_out(ticket)


@router.post(
    "/file-documents/complete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Finish uploading a checklist document",
)
async def file_document_complete(
    body: FileComplete, request: Request, partner: PartnerDep, session: DbSession
) -> Response:
    """The upload arrives as Received; only TEG verifies it."""
    await processing_partner.complete_upload(
        session, request, partner, body.document_id, body.drive_file_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
