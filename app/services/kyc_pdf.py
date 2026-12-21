"""PDFs for Processing P6: the client consent form and the compliance pack index (ReportLab)."""

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import (
    CondPageBreak,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.services.agreement_pdf import MUTED, _p, _styles

DUBAI = ZoneInfo("Asia/Dubai")
_HEADING = re.compile(r"^\d+\.\s+\S")
RESULT = {"clear": "Clear", "match": "Match found", "skipped": "Skipped", None: "Not done"}
STATE = {
    "missing": "Not started",
    "open": "Being filled in",
    "review": "With the Compliance Officer",
    "director": "Waiting for a Super Admin (high risk)",
    "approved": "Approved",
    "returned": "Returned to fix",
}
DOC_STATUS = {
    "requested": "Requested",
    "received": "Received",
    "under_review": "Under review",
    "needs_correction": "Needs correction",
    "verified": "Verified",
    "submitted": "Submitted",
    "not_applicable": "Not applicable",
}
RELATION = {
    "main": "Main applicant",
    "spouse": "Spouse",
    "child": "Child",
    "parent": "Parent",
    "sibling": "Sibling",
}
GRID = colors.HexColor("#D9DEE5")
SHADE = colors.HexColor("#F3F5F8")


def _document(buffer: io.BytesIO, title: str, footer: str) -> tuple[SimpleDocTemplate, Any]:
    def on_page(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(20 * mm, 12 * mm, footer)
        canvas.drawRightString(A4[0] - 20 * mm, 12 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=22 * mm,
        title=title,
        author="TEG Consultancy",
    )
    return doc, on_page


def _table(rows: list[list[Any]], widths: list[float], header: bool = False) -> Table:
    table = Table(rows, colWidths=widths, hAlign="LEFT")
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), SHADE))
    table.setStyle(TableStyle(style))
    return table


# --- Consent form ----------------------------------------------------------------------------


def consent_form(
    title: str,
    body: str,
    version: int,
    *,
    draft: bool,
    client: str | None = None,
    members: list[str] | None = None,
    reference: str | None = None,
) -> bytes:
    """The consent form to print and sign; lines like "3. Who we share it with" are headings."""
    buffer = io.BytesIO()
    footer = f"Consent form version {version}" + (" · DRAFT, not for use" if draft else "")
    if reference:
        footer += f" · {reference}"
    doc, on_page = _document(buffer, title, footer)
    s = _styles()
    story: list[Any] = [
        _p(title, s["title"]),
        _p("T E G Management Consultancy Co. LLC · Dubai · Lahore · Mississauga · United Kingdom",
           s["sub"]),
    ]  # fmt: skip
    if draft:
        story.append(
            _p("DRAFT: this version has not been published and must not be signed.", s["h"])
        )
    for block in re.split(r"\n\s*\n", body.strip()):
        lines = [line.rstrip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if _HEADING.match(lines[0]) and len(lines[0]) < 80:
            story.append(_p(lines[0], s["h"]))
            lines = lines[1:]
        for line in lines:
            if line.lstrip().startswith("- "):
                story.append(_p(f"•  {line.lstrip()[2:]}", s["item"]))
            else:
                story.append(_p(line, s["body"]))
    blank = "_" * 34
    rows = [
        [_p("Client name", s["cellb"]), _p(client or blank, s["cell"])],
        [_p("Family members included", s["cellb"]),
         _p(", ".join(members) if members else ("None" if client else blank), s["cell"])],
        [_p("Signature", s["cellb"]), _p("\n\n", s["cell"])],
        [_p("Date", s["cellb"]), _p("", s["cell"])],
    ]  # fmt: skip
    story += [
        Spacer(1, 8),
        KeepTogether([_table(rows, [50 * mm, 120 * mm])]),
        Spacer(1, 6),
        _p(f"Form version {version}", s["small"]),
    ]
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buffer.getvalue()


# --- Compliance pack index -------------------------------------------------------------------


@dataclass
class PackRecord:
    """An applicant's KYC record, as printed."""

    checks: list[tuple[str, str | None, str | None]]
    screened_with: str | None
    source_of_funds: str | None
    source_of_wealth: str | None
    risk: str | None
    risk_notes: str | None
    checked_by: str | None
    checked_on: date | None
    approved_by: str | None
    approved_at: datetime | None
    director_by: str | None
    director_at: datetime | None
    evidence: list[str] = field(default_factory=list)


@dataclass
class PackPerson:
    """An applicant on the file."""

    name: str
    relationship: str
    born: date | None
    nationality: str | None
    included: bool
    required: bool
    state: str
    record: PackRecord | None


@dataclass
class PackDoc:
    """A document on the file."""

    owner: str
    name: str
    status: str
    version: int | None
    file_name: str | None
    verified_by: str | None
    verified_at: datetime | None


@dataclass
class PackFile:
    """The file the pack is for."""

    number: str
    client: str
    programme: str
    office: str | None
    status: str
    stage: str | None
    opened: datetime | None
    agent_of_record: str | None
    case_manager: str | None
    consent: str | None
    generated_by: str
    generated_at: datetime


def _when(moment: datetime | None) -> str:
    return moment.astimezone(DUBAI).strftime("%d %b %Y %H:%M") if moment else "-"


def _day(day: date | None) -> str:
    return day.strftime("%d %b %Y") if day else "-"


def pack_index(file: PackFile, people: list[PackPerson], documents: list[PackDoc]) -> bytes:
    """Index of a compliance pack: the file, each applicant's KYC record, the documents."""
    buffer = io.BytesIO()
    doc, on_page = _document(
        buffer,
        f"Compliance pack {file.number}",
        f"Compliance pack {file.number} · generated {_when(file.generated_at)} (Dubai)",
    )
    s = _styles()
    cell, bold = s["cell"], s["cellb"]
    width = A4[0] - 40 * mm
    story: list[Any] = [
        _p("Compliance pack", s["title"]),
        _p(f"{file.number} · {file.client}", s["sub"]),
    ]
    facts = [
        ("Programme", file.programme),
        ("Office", file.office or "-"),
        ("Status", file.status),
        ("Stage", file.stage or "-"),
        ("Opened", _when(file.opened)),
        ("Agent of record", file.agent_of_record or "-"),
        ("Case manager", file.case_manager or "-"),
        ("Client consent", file.consent or "Not recorded"),
        ("Generated by", f"{file.generated_by}, {_when(file.generated_at)} (Dubai)"),
    ]
    story.append(_table([[_p(k, bold), _p(v, cell)] for k, v in facts], [45 * mm, width - 45 * mm]))

    story += [Spacer(1, 8), _p("Applicants and KYC", s["h"])]
    rows = [[_p(h, bold) for h in ("Applicant", "Born", "Nationality", "KYC")]]
    for person in people:
        kyc = STATE.get(person.state, person.state)
        if not person.included:
            kyc = "Not included on the file"
        elif not person.required:
            kyc = f"Not needed (under 18) · {kyc}" if person.record else "Not needed (under 18)"
        rows.append(
            [
                _p(f"{person.name}\n{RELATION.get(person.relationship, person.relationship)}",
                   cell),
                _p(_day(person.born), cell),
                _p(person.nationality or "-", cell),
                _p(kyc, cell),
            ]
        )  # fmt: skip
    story.append(_table(rows, [60 * mm, 28 * mm, 25 * mm, width - 113 * mm], header=True))

    for person in people:
        record = person.record
        if record is None:
            continue
        lines = [[_p(label, bold), _p(RESULT.get(result, result or "-") +
                                      (f"\n{notes}" if notes else ""), cell)]
                 for label, result, notes in record.checks]  # fmt: skip
        lines += [
            [_p("Screened with", bold), _p(record.screened_with or "-", cell)],
            [_p("Source of funds", bold), _p(record.source_of_funds or "-", cell)],
            [_p("Source of wealth", bold), _p(record.source_of_wealth or "-", cell)],
            [
                _p("Risk rating", bold),
                _p(
                    (record.risk or "-").capitalize()
                    + (f"\n{record.risk_notes}" if record.risk_notes else ""),
                    cell,
                ),
            ],
            [
                _p("Checked", bold),
                _p(f"{record.checked_by or '-'}, {_day(record.checked_on)}", cell),
            ],
            [
                _p("Compliance Officer", bold),
                _p(
                    f"Approved by {record.approved_by}, {_when(record.approved_at)}"
                    if record.approved_by
                    else "Not approved",
                    cell,
                ),
            ],
        ]
        if record.risk == "high":
            lines.append(
                [
                    _p("Super Admin (high risk)", bold),
                    _p(
                        f"Approved by {record.director_by}, {_when(record.director_at)}"
                        if record.director_by
                        else "Not approved",
                        cell,
                    ),
                ]
            )
        lines.append(
            [
                _p("Evidence", bold),
                _p("\n".join(record.evidence) if record.evidence else "None uploaded", cell),
            ]
        )
        story += [
            CondPageBreak(60 * mm),
            _p(f"KYC record: {person.name}", s["h2"]),
            _table(lines, [45 * mm, width - 45 * mm]),
        ]

    story += [CondPageBreak(40 * mm), Spacer(1, 6), _p("Documents", s["h"])]
    if documents:
        rows = [[_p(h, bold) for h in ("For", "Document", "Status", "Version in pack")]]
        for d in documents:
            status = DOC_STATUS.get(d.status, d.status)
            if d.verified_by:
                status += f"\n{d.verified_by}, {_when(d.verified_at)}"
            rows.append(
                [
                    _p(d.owner, cell),
                    _p(d.name, cell),
                    _p(status, cell),
                    _p(f"v{d.version} · {d.file_name}" if d.version else "No upload", cell),
                ]
            )
        story.append(_table(rows, [35 * mm, 55 * mm, 40 * mm, width - 130 * mm], header=True))
    else:
        story.append(_p("No documents on this file.", s["body"]))
    story += [
        Spacer(1, 10),
        Paragraph(
            "The pack holds the latest upload of each document and all KYC evidence. Files are "
            "in the folders <b>Documents</b> and <b>KYC evidence</b>, by person.",
            s["small"],
        ),
    ]
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buffer.getvalue()
