"""Processing P3: copying a programme's document checklist onto a file, and document maths.

Kept apart from ``processing_documents`` so ``processing_service`` (opening files, adding
applicants, the documents stage gate) can use it without a circular import.

Each included applicant gets a copy of every checklist item that applies to them (items for
the whole file are copied once). A copy is made only once per applicant and item: an item
removed from a file stays removed. Changing the checklist later never alters a running file;
"Update from checklist" on the file adds items that are new since.
"""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months
from app.models.processing import (
    Applicant,
    DocumentRequirement,
    FileDocument,
    ProcessingFile,
)
from app.schemas.processing import DocumentProgress

DONE = ("verified", "submitted")
"""Statuses that count towards progress."""
MISSING = ("requested", "needs_correction")
"""Statuses that go in the missing-documents list."""
EXPIRING_DAYS = 30


def age_on(born: date, day: date) -> int:
    """Whole years from ``born`` to ``day``."""
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def applies(applies_to: str, applicant: Applicant, today: date) -> bool:
    """Whether a checklist item is for this applicant (``file`` items are for nobody)."""
    relation = applicant.relationship_
    if applies_to == "everyone":
        return True
    if applies_to == "main":
        return relation == "main"
    if applies_to == "spouse":
        return relation == "spouse"
    if applies_to == "children":
        return relation == "child"
    if applies_to == "dependants":
        return relation != "main"
    if applies_to == "adult_dependants":
        if relation in ("parent", "sibling"):
            return True
        born = applicant.date_of_birth
        return relation == "child" and born is not None and age_on(born, today) >= 18
    return False


def expiry(issued_on: date | None, count: int | None, unit: str | None) -> date | None:
    """When a document issued on ``issued_on`` stops being valid (None if it doesn't)."""
    if issued_on is None or not count or not unit:
        return None
    if unit == "days":
        return issued_on + timedelta(days=count)
    return add_months(issued_on, count * (12 if unit == "years" else 1))


def warnings(document: FileDocument, file: ProcessingFile, today: date) -> list[str]:
    """Expiry warnings for a document.

    Expired; too little passport validity; expires before the target submission date;
    expires within 30 days.
    """
    end = document.expires_on
    if end is None or document.status == "not_applicable":
        return []
    if end < today:
        return ["expired"]
    found: list[str] = []
    months = file.program.min_passport_validity_months
    if document.is_passport and months and end < add_months(today, months):
        found.append("passport_short")
    if file.target_submission_date and end < file.target_submission_date:
        found.append("expires_before_target")
    if end <= today + timedelta(days=EXPIRING_DAYS):
        found.append("expiring_soon")
    return found


def counts(document: FileDocument, included: bool) -> bool:
    """Whether a document counts towards progress (required, applicable, applicant included)."""
    return (
        included
        and document.deleted_at is None
        and document.is_required
        and document.status != "not_applicable"
    )


def progress_of(pairs: list[tuple[FileDocument, bool]]) -> DocumentProgress:
    """Progress over (document, applicant included) pairs."""
    counted = [d for d, included in pairs if counts(d, included)]
    done = sum(1 for d in counted if d.status in DONE)
    required = len(counted)
    return DocumentProgress(
        required=required, done=done, percent=round(100 * done / required) if required else 0
    )


async def file_progress(session: AsyncSession, file_id: uuid.UUID) -> DocumentProgress:
    """Required documents verified out of all required documents on the file."""
    rows = (
        await session.execute(
            select(FileDocument, Applicant.is_included)
            .outerjoin(Applicant, Applicant.id == FileDocument.applicant_id)
            .where(FileDocument.file_id == file_id, FileDocument.deleted_at.is_(None))
        )
    ).all()
    return progress_of([(doc, included is not False) for doc, included in rows])


async def requirements(session: AsyncSession, program_id: uuid.UUID) -> list[DocumentRequirement]:
    """A programme's checklist, in order."""
    return list(
        (
            await session.scalars(
                select(DocumentRequirement)
                .where(
                    DocumentRequirement.program_id == program_id,
                    DocumentRequirement.deleted_at.is_(None),
                )
                .order_by(DocumentRequirement.position)
            )
        ).all()
    )


@dataclass
class Synced:
    """What copying the checklist added."""

    added: int
    names: list[str]


async def sync(
    session: AsyncSession,
    file: ProcessingFile,
    actor_id: uuid.UUID | None,
    today: date,
) -> Synced:
    """Copy checklist items the file doesn't have yet onto it (never removes anything)."""
    items = await requirements(session, file.program_id)
    if not items:
        return Synced(0, [])
    await session.flush()
    applicants = (
        await session.scalars(
            select(Applicant)
            .where(Applicant.file_id == file.id, Applicant.is_included.is_(True))
            .order_by(Applicant.sort_order, Applicant.created_at)
        )
    ).all()
    have = {
        (applicant_id, requirement_id)
        for applicant_id, requirement_id in (
            await session.execute(
                select(FileDocument.applicant_id, FileDocument.requirement_id).where(
                    FileDocument.file_id == file.id, FileDocument.requirement_id.is_not(None)
                )
            )
        ).all()
    }
    added: list[str] = []
    for item in items:
        owners: list[Applicant | None] = (
            [None]
            if item.applies_to == "file"
            else [a for a in applicants if applies(item.applies_to, a, today)]
        )
        for owner in owners:
            key = (owner.id if owner else None, item.id)
            if key in have:
                continue
            have.add(key)
            session.add(
                FileDocument(
                    file_id=file.id,
                    applicant_id=owner.id if owner else None,
                    requirement_id=item.id,
                    name=item.name,
                    notes=item.notes,
                    is_required=item.is_required,
                    validity_count=item.validity_count,
                    validity_unit=item.validity_unit,
                    needs_apostille=item.needs_apostille,
                    needs_translation=item.needs_translation,
                    needs_certified=item.needs_certified,
                    is_passport=item.is_passport,
                    expires_on=owner.passport_expiry if owner and item.is_passport else None,
                    sort_order=item.position,
                    created_from="checklist",
                    created_by_user_id=actor_id,
                )
            )
            added.append(f"{item.name} ({owner.full_name})" if owner else item.name)
    if added:
        await session.flush()
    return Synced(len(added), added)
