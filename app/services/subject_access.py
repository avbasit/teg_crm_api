"""Subject access export (PR-DP4): everything TEG CRM holds on one person, in one download.

Who (decided 22 Dec 2026): a Super Admin or the Compliance Officer (first or second role).
It starts from a lead and covers the person behind it (their contact record):

* the contact (with consent), every lead of the contact, their activities and tasks;
* the processing files they are on, their applicant records, file notes, KYC records;
* the documents uploaded for them (and the documents of the whole application on files where
  they are the client), KYC evidence, and payment proofs (only for someone who sees payments);
* companies formed for them (Business Formation).

The API lists the files and makes a data workbook; the browser fetches each file through the
CRM and zips it all (Vercel caps a response at ~4.5 MB). Archived files' documents are on
TEG's hard drive, so they're listed in the index but not included. Each export is logged.
"""

import io
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import PurePath
from typing import Any

from fastapi import Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import forbidden, not_found
from app.models.business import BusinessEntity
from app.models.leads import Activity, Contact, Lead, Task
from app.models.processing import (
    Applicant,
    DocumentVersion,
    FileActivity,
    FileDocument,
    FilePayment,
    KycEvidence,
    KycRecord,
    ProcessingFile,
)
from app.repositories.audit_repository import log_export
from app.schemas.processing_reports import ArchiveItem
from app.schemas.subject_access import SubjectAccessPack
from app.services import processing_money
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.processing_kyc import _safe, _unique
from app.services.processing_service import HEAD_OFFICE_TZ

ROLES = {"super_admin", "compliance_officer"}


def can_export(current: CurrentUser) -> bool:
    """Super Admin or Compliance Officer (first or second role)."""
    return any(role.key in ROLES for role in current.user.roles)


class _Person:
    """Everything held on the person, loaded once."""

    def __init__(self) -> None:
        self.contact: Contact | None = None
        self.leads: list[Lead] = []
        self.activities: list[Activity] = []
        self.tasks: list[Task] = []
        self.files: list[ProcessingFile] = []
        self.applicants: list[Applicant] = []
        self.notes: list[FileActivity] = []
        self.documents: list[FileDocument] = []
        self.versions: list[DocumentVersion] = []
        self.kyc: list[KycRecord] = []
        self.evidence: list[KycEvidence] = []
        self.payments: list[FilePayment] = []
        self.companies: list[BusinessEntity] = []

    @property
    def name(self) -> str:
        if self.contact:
            return self.contact.full_name
        return self.leads[0].full_name if self.leads else "Person"


async def _load(session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID) -> _Person:
    if not can_export(current):
        raise forbidden("Only a Super Admin or the Compliance Officer exports a person's data.")
    lead = await session.get(Lead, lead_id)
    if lead is None or lead.organization_id != current.organization_id:
        raise not_found("Lead")
    person = _Person()
    person.contact = await session.get(Contact, lead.contact_id) if lead.contact_id else None
    contact_id = person.contact.id if person.contact else None
    if contact_id:
        person.leads = list(
            (
                await session.scalars(
                    select(Lead)
                    .where(
                        Lead.contact_id == contact_id, Lead.organization_id == lead.organization_id
                    )
                    .order_by(Lead.created_at)
                )
            ).unique()
        )
    if lead not in person.leads:
        person.leads.append(lead)
    lead_ids = [x.id for x in person.leads]
    person.activities = list(
        (
            await session.scalars(
                select(Activity)
                .where(Activity.lead_id.in_(lead_ids))
                .order_by(Activity.occurred_at)
            )
        ).unique()
    )
    person.tasks = list(
        (
            await session.scalars(
                select(Task).where(Task.lead_id.in_(lead_ids)).order_by(Task.due_at)
            )
        ).unique()
    )
    mine = [Applicant.contact_id == contact_id] if contact_id else []
    file_query = select(ProcessingFile).where(
        ProcessingFile.organization_id == lead.organization_id,
        or_(
            ProcessingFile.lead_id.in_(lead_ids),
            *([ProcessingFile.contact_id == contact_id] if contact_id else []),
            *(
                [ProcessingFile.id.in_(select(Applicant.file_id).where(*mine))]
                if contact_id
                else []
            ),
        ),
    )
    person.files = list(
        (await session.scalars(file_query.order_by(ProcessingFile.opened_at))).unique()
    )
    client_files = {
        f.id
        for f in person.files
        if (contact_id and f.contact_id == contact_id) or f.lead_id in lead_ids
    }
    if person.files:
        file_ids = [f.id for f in person.files]
        applicants = (
            await session.scalars(
                select(Applicant)
                .where(Applicant.file_id.in_(file_ids))
                .order_by(Applicant.file_id, Applicant.sort_order)
            )
        ).all()
        person.applicants = [
            a
            for a in applicants
            if (contact_id and a.contact_id == contact_id)
            or (a.relationship_ == "main" and a.file_id in client_files)
        ]
        theirs = {a.id for a in person.applicants}
        if client_files:
            person.notes = list(
                (
                    await session.scalars(
                        select(FileActivity)
                        .where(
                            FileActivity.file_id.in_(list(client_files)),
                            FileActivity.body.is_not(None),
                        )
                        .order_by(FileActivity.occurred_at)
                    )
                ).all()
            )
        person.documents = [
            d
            for d in (
                await session.scalars(
                    select(FileDocument)
                    .where(FileDocument.file_id.in_(file_ids))
                    .order_by(FileDocument.file_id, FileDocument.sort_order)
                )
            ).unique()
            if d.applicant_id in theirs or (d.applicant_id is None and d.file_id in client_files)
        ]
        if person.documents:
            person.versions = list(
                (
                    await session.scalars(
                        select(DocumentVersion)
                        .where(
                            DocumentVersion.document_id.in_([d.id for d in person.documents]),
                            DocumentVersion.status == "active",
                            DocumentVersion.drive_file_id.is_not(None),
                        )
                        .order_by(DocumentVersion.document_id, DocumentVersion.version)
                    )
                ).unique()
            )
        if theirs:
            person.kyc = list(
                (
                    await session.scalars(
                        select(KycRecord).where(KycRecord.applicant_id.in_(theirs))
                    )
                ).all()
            )
        if person.kyc:
            person.evidence = list(
                (
                    await session.scalars(
                        select(KycEvidence).where(
                            KycEvidence.record_id.in_([r.id for r in person.kyc]),
                            KycEvidence.status == "active",
                            KycEvidence.drive_file_id.is_not(None),
                        )
                    )
                ).unique()
            )
        if client_files:
            person.payments = list(
                (
                    await session.scalars(
                        select(FilePayment)
                        .where(
                            FilePayment.file_id.in_(list(client_files)),
                            FilePayment.deleted_at.is_(None),
                        )
                        .order_by(FilePayment.file_id, FilePayment.created_at)
                    )
                ).all()
            )
    person.companies = list(
        (
            await session.scalars(
                select(BusinessEntity).where(
                    BusinessEntity.lead_id.in_(lead_ids), BusinessEntity.deleted_at.is_(None)
                )
            )
        ).unique()
    )
    return person


def _items(person: _Person, with_proofs: bool) -> tuple[list[ArchiveItem], list[str]]:
    """The stored files to fetch, and the ones left out (archived offline)."""
    prefix = get_settings().api_prefix
    files = {f.id: f for f in person.files}
    names = {a.id: a.full_name for a in person.applicants}
    documents = {d.id: d for d in person.documents}
    used: set[str] = {"00 index.txt", "data.xlsx"}
    items: list[ArchiveItem] = []
    left_out: list[str] = []
    for v in person.versions:
        doc = documents[v.document_id]
        file = files[doc.file_id]
        if file.archived_at:
            left_out.append(f"{file.file_number}: {doc.name} v{v.version}")
            continue
        owner = _safe(
            names.get(doc.applicant_id, "Application") if doc.applicant_id else "Application"
        )
        name = _safe(f"{doc.name} v{v.version}") + PurePath(v.file_name).suffix.lower()
        items.append(
            ArchiveItem(
                path=_unique(f"Documents/{_safe(file.file_number)}/{owner}/{name}", used),
                url=f"{prefix}/processing/document-versions/{v.id}/file",
                mime_type=v.mime_type,
                size_bytes=int(v.size_bytes),
            )
        )
    records = {r.id: r for r in person.kyc}
    for e in person.evidence:
        file = files[records[e.record_id].file_id]
        if file.archived_at:
            left_out.append(f"{file.file_number}: KYC evidence {e.file_name}")
            continue
        items.append(
            ArchiveItem(
                path=_unique(f"KYC evidence/{_safe(file.file_number)}/{_safe(e.file_name)}", used),
                url=f"{prefix}/processing/kyc-evidence/{e.id}/file",
                mime_type=e.mime_type,
                size_bytes=int(e.size_bytes),
            )
        )
    if with_proofs:
        for p in person.payments:
            if p.proof_status != "active" or not p.proof_drive_file_id:
                continue
            file = files[p.file_id]
            if file.archived_at:
                left_out.append(f"{file.file_number}: proof of payment {p.label}")
                continue
            suffix = PurePath(p.proof_file_name or "").suffix.lower()
            items.append(
                ArchiveItem(
                    path=_unique(
                        f"Payments/{_safe(file.file_number)}/{_safe(p.label)} proof{suffix}", used
                    ),
                    url=f"{prefix}/processing/payments/{p.id}/proof",
                    mime_type=p.proof_mime_type or "application/octet-stream",
                    size_bytes=int(p.proof_size_bytes or 0),
                )
            )
    return items, left_out


async def pack(
    session: AsyncSession, request: Request, current: CurrentUser, lead_id: uuid.UUID
) -> SubjectAccessPack:
    """What goes into the export zip; logged as a download of the person's data."""
    person = await _load(session, current, lead_id)
    with_proofs = processing_money.allowed(current).amounts
    items, left_out = _items(person, with_proofs)
    today = now_utc().astimezone(HEAD_OFFICE_TZ)
    lines = [
        f"TEG CRM: personal data held on {person.name}",
        f"Exported {today:%d %b %Y %H:%M} (Dubai) by {current.user.full_name}",
        "",
        "data.xlsx: every record, one sheet per kind:",
        f"  leads {len(person.leads)}, activities {len(person.activities)},",
        f"  tasks {len(person.tasks)},",
        f"  processing files {len(person.files)}, applicant records {len(person.applicants)},",
        f"  file notes {len(person.notes)}, documents {len(person.documents)},",
        f"  KYC records {len(person.kyc)}, payments {len(person.payments)},",
        f"  companies {len(person.companies)}",
        "",
        f"Stored files included: {len(items)}",
        *[f"  {i.path}" for i in items],
    ]
    if left_out:
        lines += [
            "",
            "Archived offline (on TEG's hard drive, not included):",
            *[f"  {x}" for x in left_out],
        ]
    if not with_proofs and any(p.proof_status == "active" for p in person.payments):
        lines += ["", "Payment proofs are not included: you can't see payments."]
    await log_export(
        session,
        request,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        what="subject_access",
        details={"lead_id": str(lead_id), "person": person.name, "files": len(items)},
    )
    return SubjectAccessPack(
        zip_name=f"{_safe(person.name)} - personal data {today:%Y-%m-%d}.zip",
        workbook_url=f"{get_settings().api_prefix}/leads/{lead_id}/data-export/workbook",
        items=items,
        index_text="\n".join(lines) + "\n",
    )


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(HEAD_OFFICE_TZ).replace(tzinfo=None)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (dict, list)):
        return str(value) if value else None
    return value


async def workbook(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID
) -> tuple[str, bytes]:
    """The person's records as an Excel workbook (one sheet per kind of record)."""
    from openpyxl import Workbook  # noqa: PLC0415 - only needed here
    from openpyxl.styles import Font  # noqa: PLC0415

    person = await _load(session, current, lead_id)
    book = Workbook()
    book.remove(book.active)
    bold = Font(bold=True)
    files = {f.id: f.file_number for f in person.files}
    applicants = {a.id: a.full_name for a in person.applicants}

    def sheet(title: str, header: list[str], rows: list[list[Any]]) -> None:
        ws = book.create_sheet(title)
        ws.append(header)
        for cell in ws[1]:
            cell.font = bold
        for row in rows:
            ws.append([_cell(v) for v in row])
        for column in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in column)
            ws.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 60)
        ws.freeze_panes = "A2"

    c = person.contact
    sheet(
        "Person",
        ["Field", "Value"],
        [
            ["Name", person.name],
            ["Phone", c.phone_e164 if c else person.leads[0].phone_e164],
            ["Email", c.email if c else person.leads[0].email],
            ["City", c.city if c else person.leads[0].city],
            ["Consent given on", c.consent_on if c else None],
            ["Consent form version", c.consent_version if c else None],
            ["Consent method", c.consent_method if c else None],
            ["Consent notes", c.consent_notes if c else None],
        ],
    )
    sheet(
        "Leads",
        ["Created", "Name", "Phone", "WhatsApp", "Email", "City", "Programme", "Status", "Owner",
         "Source", "Sub-source", "Country of interest", "Budget", "Education", "English test",
         "Age", "Family", "Notes", "Form answers", "Deal value", "Deal currency"],
        [[x.created_at, x.full_name, x.phone_e164, x.whatsapp_e164, x.email, x.city,
          x.program.name if x.program else None, x.status.name if x.status else None,
          x.owner.full_name if x.owner else None, x.source, x.sub_source, x.country_of_interest,
          x.budget_text, x.education_level, x.english_test_status, x.age_text, x.has_family,
          x.notes, x.form_answers, x.deal_value, x.deal_currency] for x in person.leads],
    )  # fmt: skip
    sheet(
        "Activities",
        ["When", "Type", "Outcome", "Notes", "By"],
        [[a.occurred_at, a.type, a.outcome, a.notes, a.user.full_name if a.user else None]
         for a in person.activities],
    )  # fmt: skip
    sheet(
        "Tasks",
        ["Due", "Type", "Title", "Notes", "Assigned to", "Completed"],
        [[t.due_at, t.type, t.title, t.notes, t.assignee.full_name if t.assignee else None,
          t.completed_at] for t in person.tasks],
    )  # fmt: skip
    sheet(
        "Processing files",
        ["File", "Programme", "Status", "Stage", "Opened", "Closed", "Reason", "Archived offline"],
        [[f.file_number, f.program.name, f.status,
          f.current_stage.name if f.current_stage else None, f.opened_at, f.closed_at,
          f.close_reason, f.archived_at] for f in person.files],
    )  # fmt: skip
    sheet(
        "Applicant records",
        ["File", "Name", "Relationship", "Date of birth", "Nationality", "Passport number",
         "Passport expiry", "Valid until", "Included"],
        [[files.get(a.file_id), a.full_name, a.relationship_, a.date_of_birth, a.nationality,
          a.passport_number, a.passport_expiry, a.valid_until, a.is_included]
         for a in person.applicants],
    )  # fmt: skip
    sheet(
        "File notes",
        ["File", "When", "Visibility", "Note"],
        [[files.get(n.file_id), n.occurred_at, n.visibility, n.body] for n in person.notes],
    )
    sheet(
        "Documents",
        ["File", "For", "Document", "Status", "Issued", "Expires", "Verified"],
        [[files.get(d.file_id), applicants.get(d.applicant_id, "Application") if d.applicant_id
          else "Application", d.name, d.status, d.issued_on, d.expires_on, d.verified_at]
         for d in person.documents],
    )  # fmt: skip
    sheet(
        "KYC",
        ["File", "Applicant", "PEP", "Sanctions", "Adverse media", "Screened with",
         "Source of funds", "Source of wealth", "Risk", "Checked on", "Status"],
        [[files.get(r.file_id), applicants.get(r.applicant_id), r.pep, r.sanctions,
          r.adverse_media, r.screened_with, r.source_of_funds, r.source_of_wealth,
          r.risk_rating, r.checked_on, r.status] for r in person.kyc],
    )  # fmt: skip
    sheet(
        "Payments",
        ["File", "Kind", "Type", "Label", "Amount", "Currency", "Status", "Due", "Paid on",
         "Method", "Reference"],
        [[files.get(p.file_id), p.kind, p.type, p.label, p.amount, p.currency, p.status,
          p.due_on, p.paid_on, p.method, p.reference] for p in person.payments],
    )  # fmt: skip
    sheet(
        "Companies",
        ["Company", "Jurisdiction", "Country", "City", "Registered", "Renewal", "Status"],
        [[e.company_name, e.jurisdiction_name, e.country, e.city, e.registration_date,
          e.renewal_date, e.status] for e in person.companies],
    )  # fmt: skip
    out = io.BytesIO()
    book.save(out)
    name = f"{_safe(person.name)} - personal data {date.today():%Y-%m-%d}.xlsx"
    return name, out.getvalue()
