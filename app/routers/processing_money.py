"""Processing P5: fee templates, payments and partner commission on files, exchange rates."""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response

from app.core.database import DbSession
from app.dependencies import CurrentUserDep, RequirePermission
from app.schemas.common import ErrorResponse
from app.schemas.processing_money import (
    CommissionPaidIn,
    CommissionQueue,
    CommissionView,
    DecideIn,
    FeeTemplateOut,
    FeeTemplateSave,
    FeeTemplateSummary,
    FileMoneyOut,
    FxRateIn,
    FxRatesOut,
    PaymentIn,
    PaymentQueue,
    PaymentUpdate,
    ProofUploadComplete,
    ProofUploadStart,
    ProofUploadTicket,
    QueueView,
    ReasonIn,
    RecordPaymentIn,
    RefundIn,
    SignOffIn,
)
from app.services import processing_commission, processing_money
from app.services.processing_money import PAY, RATES, TEMPLATES
from app.services.processing_service import MENU

router = APIRouter(tags=["processing"], responses={403: {"model": ErrorResponse}})
ERRORS = {
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}
FILE_VIEW = RequirePermission(MENU, "view")


# --- Fee templates -------------------------------------------------------------------------------


@router.get(
    "/settings/fee-templates",
    response_model=list[FeeTemplateSummary],
    dependencies=[RequirePermission(TEMPLATES, "view")],
)
async def fee_templates(current: CurrentUserDep, session: DbSession) -> list[FeeTemplateSummary]:
    """Every programme with the size of its fee template."""
    return await processing_money.template_summaries(session, current)


@router.get(
    "/settings/fee-templates/{program_id}",
    response_model=FeeTemplateOut,
    responses=ERRORS,
    dependencies=[RequirePermission(TEMPLATES, "view")],
)
async def fee_template(
    program_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> FeeTemplateOut:
    """A programme's fee template."""
    return await processing_money.fee_template(session, current, program_id)


@router.put(
    "/settings/fee-templates/{program_id}",
    response_model=FeeTemplateOut,
    responses=ERRORS,
    dependencies=[RequirePermission(TEMPLATES, "edit")],
)
async def save_fee_template(
    program_id: uuid.UUID,
    body: FeeTemplateSave,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FeeTemplateOut:
    """Replace a programme's fee template (files already open keep theirs)."""
    return await processing_money.save_fee_template(session, request, current, program_id, body)


# --- Exchange rates ---------------------------------------------------------------------------


@router.get(
    "/settings/exchange-rates",
    response_model=FxRatesOut,
    dependencies=[RequirePermission(RATES, "view")],
)
async def exchange_rates(session: DbSession) -> FxRatesOut:
    """Latest rate per currency and the last 30 days."""
    return await processing_money.rates_page(session)


@router.put(
    "/settings/exchange-rates",
    response_model=FxRatesOut,
    responses=ERRORS,
    dependencies=[RequirePermission(RATES, "edit")],
)
async def set_exchange_rate(
    body: FxRateIn, request: Request, current: CurrentUserDep, session: DbSession
) -> FxRatesOut:
    """Set a rate for a day by hand."""
    return await processing_money.set_rate(session, request, current, body)


@router.post(
    "/settings/exchange-rates/fetch",
    response_model=FxRatesOut,
    dependencies=[RequirePermission(RATES, "edit")],
)
async def fetch_exchange_rates(session: DbSession) -> FxRatesOut:
    """Fetch today's rates now (manual rates stay)."""
    await processing_money.fetch_rates(session)
    return await processing_money.rates_page(session)


# --- Payments on a file -----------------------------------------------------------------------


@router.get(
    "/processing/files/{file_id}/payments",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def file_payments(
    file_id: uuid.UUID, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """The Payments tab (amounts only with the Payments view right)."""
    return await processing_money.file_money(session, current, file_id)


@router.post(
    "/processing/files/{file_id}/payments",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def add_payment(
    file_id: uuid.UUID,
    body: PaymentIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Add a payment to the schedule."""
    return await processing_money.add_payment(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/payments/from-template",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def apply_fee_template(
    file_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Add the fee template payments the file doesn't have yet."""
    return await processing_money.apply_template(session, request, current, file_id)


@router.post(
    "/processing/files/{file_id}/refunds",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def request_refund(
    file_id: uuid.UUID,
    body: RefundIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Ask for a refund (Finance approves it)."""
    return await processing_money.request_refund(session, request, current, file_id, body)


@router.post(
    "/processing/files/{file_id}/finance-sign-off",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def finance_sign_off(
    file_id: uuid.UUID,
    body: SignOffIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Sign the file's money off, or undo that (Finance)."""
    return await processing_money.sign_off(session, request, current, file_id, body.signed)


@router.patch(
    "/processing/payments/{payment_id}",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def update_payment(
    payment_id: uuid.UUID,
    body: PaymentUpdate,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Change a payment that isn't settled."""
    return await processing_money.update_payment(session, request, current, payment_id, body)


@router.post(
    "/processing/payments/{payment_id}/record",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def record_payment(
    payment_id: uuid.UUID,
    body: RecordPaymentIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Record money received (or an approved refund paid out)."""
    return await processing_money.record_payment(session, request, current, payment_id, body)


@router.post(
    "/processing/payments/{payment_id}/unrecord",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def unrecord_payment(
    payment_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Undo a payment recorded by mistake."""
    return await processing_money.unrecord_payment(session, request, current, payment_id)


@router.post(
    "/processing/payments/{payment_id}/waive",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def waive_payment(
    payment_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Waive a charge (with a reason)."""
    return await processing_money.waive_payment(session, request, current, payment_id, body.reason)


@router.post(
    "/processing/payments/{payment_id}/lift-gate",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def lift_gate(
    payment_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Let the file move on before this payment arrives (Finance, with a reason)."""
    return await processing_money.lift_gate(session, request, current, payment_id, body.reason)


@router.post(
    "/processing/payments/{payment_id}/decide",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def decide_refund(
    payment_id: uuid.UUID,
    body: DecideIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Approve or reject a refund (Finance)."""
    return await processing_money.decide_refund(session, request, current, payment_id, body)


@router.delete(
    "/processing/payments/{payment_id}",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def remove_payment(
    payment_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Remove a payment added by mistake."""
    return await processing_money.remove_payment(session, request, current, payment_id)


@router.post(
    "/processing/payments/{payment_id}/proof",
    response_model=ProofUploadTicket,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def start_proof_upload(
    payment_id: uuid.UUID,
    body: ProofUploadStart,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> ProofUploadTicket:
    """Start uploading a proof of payment (the browser sends the file to Drive)."""
    url = await processing_money.start_proof_upload(session, request, current, payment_id, body)
    return ProofUploadTicket(payment_id=payment_id, upload_url=url)


@router.post(
    "/processing/payments/proof/complete",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def complete_proof_upload(
    body: ProofUploadComplete, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """The proof reached Drive: keep it."""
    return await processing_money.complete_proof_upload(
        session, request, current, body.payment_id, body.drive_file_id
    )


@router.get(
    "/processing/payments/{payment_id}/proof",
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def proof_file(
    payment_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
    part: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    """One part of a proof of payment; header ``X-Parts`` says how many."""
    got = await processing_money.download_proof(session, current, payment_id, part, request)
    return Response(
        content=got.content,
        media_type="application/octet-stream",
        headers={
            "X-Parts": str(got.parts),
            "X-File-Name": quote(got.file_name),
            "X-File-Type": got.mime_type,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# --- Payments page -------------------------------------------------------------------------------


@router.get(
    "/processing/payments",
    response_model=PaymentQueue,
    dependencies=[RequirePermission(PAY, "view"), FILE_VIEW],
)
async def payments_queue(
    current: CurrentUserDep, session: DbSession, view: QueueView = "overdue"
) -> PaymentQueue:
    """Payments across files: overdue, due in 30 days, refunds to settle, received lately."""
    return await processing_money.queue(session, current, view)


# --- Partner commission ------------------------------------------------------------------------


@router.post(
    "/processing/files/{file_id}/commissions/recalculate",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def recalculate_commission(
    file_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Work the partner commission out again from the TEG fee payments (Finance)."""
    return await processing_commission.recalculate(session, request, current, file_id)


@router.post(
    "/processing/commissions/{commission_id}/approve",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def approve_commission(
    commission_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Approve commission earned (Finance)."""
    return await processing_commission.approve(session, request, current, commission_id)


@router.post(
    "/processing/commissions/{commission_id}/paid",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def commission_paid(
    commission_id: uuid.UUID,
    body: CommissionPaidIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Record commission paid to the partner, or a clawback recovered (Finance)."""
    return await processing_commission.mark_paid(session, request, current, commission_id, body)


@router.post(
    "/processing/commissions/{commission_id}/unpaid",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def commission_unpaid(
    commission_id: uuid.UUID, request: Request, current: CurrentUserDep, session: DbSession
) -> FileMoneyOut:
    """Undo a commission payment recorded by mistake (Finance)."""
    return await processing_commission.unmark_paid(session, request, current, commission_id)


@router.post(
    "/processing/commissions/{commission_id}/reverse",
    response_model=FileMoneyOut,
    responses=ERRORS,
    dependencies=[FILE_VIEW],
)
async def reverse_commission(
    commission_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    current: CurrentUserDep,
    session: DbSession,
) -> FileMoneyOut:
    """Cancel commission that won't be paid, with a reason (Finance)."""
    return await processing_commission.reverse(
        session, request, current, commission_id, body.reason
    )


@router.get(
    "/processing/commissions",
    response_model=CommissionQueue,
    dependencies=[RequirePermission(PAY, "view"), FILE_VIEW],
)
async def commissions_queue(
    current: CurrentUserDep, session: DbSession, view: CommissionView = "accrued"
) -> CommissionQueue:
    """Partner commission across files: to approve, to pay, paid in the last 90 days."""
    return await processing_commission.queue(session, current, view)
