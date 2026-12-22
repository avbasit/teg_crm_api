"""`/jobs`: scheduled work, triggered by GitHub Actions (Vercel Hobby allows only daily cron).

Each call must send ``Authorization: Bearer <CRON_SECRET>``. GET is used so the
schedulers need no request body.
"""

import hmac
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Header

from app.core.config import get_settings
from app.core.database import DbSession
from app.core.errors import AppError
from app.integrations.meta import MetaError
from app.services import (
    bell_push,
    calendar_sync,
    compliance_service,
    meta_service,
    partner_marketing_service,
    pii_backfill,
    processing_alerts,
    processing_money,
    staff_library_service,
)

router = APIRouter(prefix="/jobs", tags=["jobs"], include_in_schema=False)
log = logging.getLogger(__name__)
UNAUTHORIZED = AppError(401, "unauthorized", "Missing or wrong job secret.")


def _check(authorization: str | None) -> None:
    secret = get_settings().cron_secret
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not secret or not given or not hmac.compare_digest(given, secret):
        raise UNAUTHORIZED


@router.get("/{job}")
async def run_job(
    job: Literal[
        "leads",
        "spend",
        "compliance-reminders",
        "marketing",
        "processing-alerts",
        "push",
        "fx-rates",
    ],
    session: DbSession,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, object]:
    """``leads``: catch missed leads (every 15 min). ``spend``: sync ad spend (daily).

    ``compliance-reminders``: Business Formation renewal / CT / VAT reminders (08:00 Dubai).
    ``marketing``: pick up marketing material (partner and staff) added in Google Drive.
    ``processing-alerts``: stage overrun, documents, RFE and inactivity alerts (hourly);
    also encrypts passport numbers and dates of birth written before encryption.
    ``push``: phone notifications for new leads, task reminders and notices (every 5 min);
    also retries lead follow-ups waiting to reach Google Calendar.
    ``fx-rates``: today's exchange rates to AED (daily).
    """
    _check(authorization)
    if job == "fx-rates":
        return {"job": job, "results": await processing_money.fetch_rates(session)}
    if job == "push":
        return {
            "job": job,
            "results": await bell_push.run_job(session),
            "calendar": await calendar_sync.run_job(session),
        }
    if job == "processing-alerts":
        return {
            "job": job,
            "results": await processing_alerts.run_job(session),
            "encryption": await pii_backfill.run(session),
        }
    if job == "marketing":
        return {
            "job": job,
            "results": await partner_marketing_service.run_job(session),
            "staff_library": await staff_library_service.run_job(session),
        }
    if job == "compliance-reminders":
        return {"job": job, "results": await compliance_service.run_daily(session)}
    results: dict[str, object] = {}
    for integration in await meta_service.connected_integrations(session):
        key = f"meta:{integration.organization_id}"
        try:
            if job == "leads":
                results[key] = await meta_service.sync_leads(session, integration)
            else:
                results[key] = {"spend_rows": await meta_service.sync_spend(session, integration)}
        except MetaError as exc:  # one organisation's failure doesn't stop the others
            log.warning("job %s failed for %s: %s", job, key, exc)
            results[key] = {"error": str(exc)}
    return {"job": job, "results": results}
