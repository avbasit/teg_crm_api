"""Encrypt passport numbers and dates of birth written before encryption (PR-SEC2).

Runs with the hourly ``processing-alerts`` job; once every row is encrypted it finds nothing.
"""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core import pii
from app.core.config import get_settings
from app.models.processing import Applicant

BATCH = 500


async def run(session: AsyncSession) -> dict[str, int | str]:
    """Encrypt up to 500 applicants' plain values and fill missing passport hashes."""
    if not get_settings().integrations_secret_key:
        return {"skipped": "no key"}
    raw = Applicant.__table__.c
    plain = f"{pii.TOKEN_PREFIX}%"
    ids = list(
        (
            await session.scalars(
                select(raw.id)
                .where(
                    or_(
                        (raw.passport_number.is_not(None)) & ~raw.passport_number.like(plain),
                        (raw.date_of_birth.is_not(None)) & ~raw.date_of_birth.like(plain),
                        (raw.passport_number.is_not(None)) & raw.passport_hash.is_(None),
                    )
                )
                .limit(BATCH)
            )
        ).all()
    )
    if not ids:
        return {"encrypted": 0}
    for applicant in await session.scalars(select(Applicant).where(Applicant.id.in_(ids))):
        flag_modified(applicant, "passport_number")
        flag_modified(applicant, "date_of_birth")
        applicant.passport_hash = pii.passport_hash(applicant.passport_number)
    await session.commit()
    return {"encrypted": len(ids)}
