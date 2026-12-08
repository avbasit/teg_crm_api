"""Agreement and Annex 1 PDFs (ReportLab, pure Python, so it runs on Vercel).

A template is an ordered list of clauses, each tagged ``always``, ``company`` or
``individual``. Clause text can use merge fields such as ``{legal_name}``; unknown
fields are left as written. Every page carries the agreement reference in its footer.

TEG's own templates (8 Dec 2026) number their sections themselves ("1. ENGAGEMENT",
"2.1 Program Information"): headings are printed as written, a blank line starts a new
paragraph and "a. ..." lines are indented. Templates without numbers (the first
placeholder version) are numbered automatically, with a partner details table.
"""

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    CondPageBreak,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

APPLIES = ("always", "company", "individual")
MERGE_FIELDS = (
    "partner_type",
    "legal_name",
    "signatory_name",
    "contact_person_name",
    "phone",
    "email",
    "address",
    "programmes",
    "engagement_type",
    "reference",
    "date",
)
_FIELD = re.compile(r"\{([a-z_]+)\}")
_NUMBERED = re.compile(r"^\d+\.")
_SUBSECTION = re.compile(r"^\d+\.\d+")
_ITEM = re.compile(r"^[a-z]\.\s")
PARTY = {"b2b_collaborator": "Collaborator", "submission_agent": "Partner"}
ANNEX_INTRO = {
    "b2b_collaborator": (
        "This Annex forms an integral part of the Agreement (Section 7). It sets out, for each "
        "programme, the commission (referral fee) payable to the Collaborator for clients "
        "closed under the Agreement, and the professional / processing fee. Referral fees are "
        "payable only on client payments actually received and cleared by the Principal, as "
        "set out in Section 7. This Annex applies until replaced by a revised Annex 1 issued "
        "under Section 7.4."
    ),
    "submission_agent": (
        "This Annex forms an integral part of the Agreement (Section 7). It sets out, for each "
        "programme, the commission (referral fee) payable to the Partner and the professional / "
        "processing fee (the service fees payable to the Principal) for cases registered under "
        "the Agreement. This Annex applies until replaced by a revised Annex 1 issued under "
        "Section 7.4."
    ),
}
WITNESS_BLOCK = 200  # points: the closing sentence plus the signature table
INK = colors.HexColor("#1f2937")
MUTED = colors.HexColor("#6b7280")
RULE = colors.HexColor("#d1d5db")
BAND = colors.HexColor("#f3f4f6")


@dataclass
class AnnexRow:
    """One programme's commission in Annex 1."""

    program_name: str
    rate_type: str | None
    rate_value: Decimal | None
    currency: str | None
    notes: str | None
    fee_rate_type: str | None = None
    fee_rate_value: Decimal | None = None
    fee_currency: str | None = None
    fee_notes: str | None = None

    @staticmethod
    def text(
        rate_type: str | None, value: Decimal | None, currency: str | None, none: str = "None"
    ) -> str:
        """``12.5%``, ``USD 1,500.00``, ``No commission`` / ``No fee`` or ``To be agreed``."""
        if rate_type == "none":
            return none
        if rate_type is None or rate_type == "tba" or value is None:
            return "To be agreed"
        if rate_type == "percent":
            return f"{Decimal(value).normalize():f}%"
        return f"{currency or ''} {Decimal(value):,.2f}".strip()

    @property
    def rate_text(self) -> str:
        """The commission."""
        return self.text(self.rate_type, self.rate_value, self.currency, "No commission")

    @property
    def fee_text(self) -> str:
        """The professional / processing fee."""
        return self.text(self.fee_rate_type, self.fee_rate_value, self.fee_currency, "No fee")

    @property
    def notes_text(self) -> str:
        """Both notes, labelled when there are two."""
        if self.notes and self.fee_notes:
            return f"Commission: {self.notes}\nFee: {self.fee_notes}"
        return self.notes or (f"Fee: {self.fee_notes}" if self.fee_notes else "")


@dataclass
class AgreementData:
    """Everything printed on one agreement."""

    title: str
    reference: str
    version: int
    generated_on: date
    engagement_label: str
    partner_type: str
    fields: dict[str, str]
    clauses: list[dict[str, Any]]
    annex: list[AnnexRow] = field(default_factory=list)
    annex_version: int = 1
    include_agreement: bool = True
    engagement_type: str = "b2b_collaborator"

    @property
    def party(self) -> str:
        """What the agreement calls the partner: "Collaborator" or "Partner"."""
        return PARTY.get(self.engagement_type, "Partner")


def clauses_for(clauses: list[dict[str, Any]], partner_type: str) -> list[dict[str, Any]]:
    """The clauses that apply to a company or an individual, in order."""
    return [c for c in clauses if c.get("applies", "always") in ("always", partner_type)]


def merge(text: str, fields: dict[str, str]) -> str:
    """Fill ``{field}`` placeholders; unknown ones stay as written."""
    return _FIELD.sub(lambda m: fields.get(m.group(1), m.group(0)), text)


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "body",
        parent=base["BodyText"],
        fontName="Helvetica",
        fontSize=10,
        leading=14.5,
        textColor=INK,
        spaceAfter=6,
    )
    return {
        "title": ParagraphStyle(
            "title",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=17,
            leading=21,
            alignment=TA_CENTER,
            spaceAfter=4,
        ),
        "sub": ParagraphStyle(
            "sub", parent=body, textColor=MUTED, alignment=TA_CENTER, spaceAfter=14
        ),
        "h": ParagraphStyle(
            "h",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=15,
            spaceBefore=8,
            spaceAfter=3,
        ),
        "h2": ParagraphStyle(
            "h2",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=14,
            spaceBefore=4,
            spaceAfter=2,
        ),
        "item": ParagraphStyle(
            "item", parent=body, leftIndent=18, firstLineIndent=-12, spaceAfter=3
        ),
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=9, leading=12, spaceAfter=0),
        "cellb": ParagraphStyle(
            "cellb", parent=body, fontName="Helvetica-Bold", fontSize=9, leading=12, spaceAfter=0
        ),
        "small": ParagraphStyle("small", parent=body, fontSize=8.5, leading=12, textColor=MUTED),
    }


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


def numbered(clauses: list[dict[str, Any]]) -> bool:
    """Whether the template numbers its own sections (TEG's templates do)."""
    return any(_NUMBERED.match(str(c.get("heading") or "")) for c in clauses)


def _blocks(text: str, s: dict[str, ParagraphStyle]) -> list[Paragraph]:
    """A clause's text: blank lines separate paragraphs; "a. ..." lines are list items."""
    out = []
    for block in (b.strip() for b in text.split("\n\n")):
        if not block:
            continue
        lines = block.split("\n")
        if len(lines) > 1 and all(_ITEM.match(line) for line in lines[1:]):
            out.append(_p(lines[0], s["body"]))
            out += [_p(line, s["item"]) for line in lines[1:]]
        else:
            out.append(_p(block, s["body"]))
    return out


def _details_table(data: AgreementData, s: dict[str, ParagraphStyle]) -> Table:
    f = data.fields
    company = data.partner_type == "company"
    rows = [
        ("Partner type", "Company" if company else "Individual"),
        ("Company name" if company else "Full name", f.get("legal_name", "")),
    ]
    if company:
        rows += [
            ("Signatory", f.get("signatory_name", "")),
            ("Contact person", f.get("contact_person_name", "")),
        ]
    rows += [
        ("Phone", f.get("phone", "")),
        ("Email", f.get("email", "")),
        ("Company address" if company else "Residential address", f.get("address", "")),
        ("Engagement", data.engagement_label),
        ("Programmes", f.get("programmes", "")),
    ]
    table = Table(
        [[_p(k, s["cellb"]), _p(v, s["cell"])] for k, v in rows], colWidths=[42 * mm, None]
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
                ("BACKGROUND", (0, 0), (0, -1), BAND),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return table


def _signatures(data: AgreementData, s: dict[str, ParagraphStyle]) -> list[Any]:
    """Both signature blocks, laid out as in TEG's templates."""
    company = data.partner_type == "company"
    partner_name = data.fields.get("legal_name", "")
    blank = "______________________________"
    left = [
        _p("For and on behalf of the Principal", s["cellb"]),
        _p("T E G Management Consultancy Co. LLC", s["cell"]),
        _p(f"Name: {blank}", s["cell"]),
        _p(f"Title: {blank}", s["cell"]),
        _p(f"Signature: {blank}", s["cell"]),
        _p(f"Date: {blank}", s["cell"]),
    ]
    if company:
        right = [
            _p(f"For and on behalf of the {data.party}", s["cellb"]),
            _p(f"Company: {partner_name}", s["cell"]),
            _p(f"Name: {data.fields.get('signatory_name') or blank}", s["cell"]),
            _p(f"Title: {blank}", s["cell"]),
            _p(f"Signature: {blank}", s["cell"]),
            _p(f"Date: {blank}", s["cell"]),
        ]
    else:
        right = [
            _p(f"The {data.party}", s["cellb"]),
            _p("", s["cell"]),
            _p(f"Name: {partner_name}", s["cell"]),
            _p("", s["cell"]),
            _p(f"Signature: {blank}", s["cell"]),
            _p(f"Date: {blank}", s["cell"]),
        ]
    table = Table([[a, b] for a, b in zip(left, right, strict=True)], colWidths=[85 * mm, 85 * mm])
    table.setStyle(
        TableStyle([("TOPPADDING", (0, 0), (-1, -1), 7), ("VALIGN", (0, 0), (-1, -1), "TOP")])
    )
    # Never split the signatures: a new page only if the whole block doesn't fit.
    return [CondPageBreak(160), Spacer(1, 12), table]


def _annex(data: AgreementData, s: dict[str, ParagraphStyle]) -> list[Any]:
    label = "ANNEX 1 – PRICING, REFERRAL FEES AND COMMISSION"
    if data.annex_version > 1:
        label += f" (REVISION {data.annex_version})"
    intro = ANNEX_INTRO.get(data.engagement_type, ANNEX_INTRO["b2b_collaborator"])
    story: list[Any] = [
        _p(label, s["title"]),
        _p(f"{data.engagement_label} Agreement · {data.reference}", s["sub"]),
        _p(intro, s["body"]),
        Spacer(1, 6),
    ]
    rows = [
        [
            _p("Programme", s["cellb"]),
            _p("Commission", s["cellb"]),
            _p("Professional / processing fee", s["cellb"]),
            _p("Notes", s["cellb"]),
        ]
    ]
    rows += [
        [
            _p(r.program_name, s["cell"]),
            _p(r.rate_text, s["cell"]),
            _p(r.fee_text, s["cell"]),
            _p(r.notes_text, s["cell"]),
        ]
        for r in data.annex
    ]
    if len(rows) == 1:
        rows.append([_p("No programmes selected", s["cell"])] + [_p("", s["cell"])] * 3)
    table = Table(rows, colWidths=[52 * mm, 30 * mm, 38 * mm, None], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), BAND),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story += [table, *_signatures(data, s)]
    return story


def render(data: AgreementData) -> bytes:
    """The PDF: agreement clauses, signature block, then Annex 1 on its own page."""
    buffer = io.BytesIO()
    footer = f"{data.reference} · v{data.version}"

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
        topMargin=20 * mm,
        bottomMargin=22 * mm,
        title=f"{data.title} {data.reference}",
        author="TEG Consultancy",
    )
    s = _styles()
    story: list[Any] = []
    if data.include_agreement:
        own_numbers = numbered(data.clauses)
        story += [
            _p(data.title, s["title"]),
            _p(
                f"Reference {data.reference} · Version {data.version} · "
                f"{data.generated_on:%d %B %Y}",
                s["sub"],
            ),
        ]
        if not own_numbers:
            story += [_details_table(data, s), Spacer(1, 10)]
        for number, clause in enumerate(clauses_for(data.clauses, data.partner_type), start=1):
            heading = str(clause.get("heading") or "").strip()
            if own_numbers:
                if heading:
                    style = s["h2"] if _SUBSECTION.match(heading) else s["h"]
                    story.append(_p(heading, style))
            else:
                story.append(_p(f"{number}. {heading}" if heading else f"{number}.", s["h"]))
            text = merge(str(clause.get("text") or ""), data.fields)
            if not heading and text.startswith("IN WITNESS"):
                story.append(CondPageBreak(WITNESS_BLOCK))  # keep it with the signatures
            story += _blocks(text, s)
        if not own_numbers:
            story.append(_p("Annex 1 (Commissions) forms part of this agreement.", s["small"]))
        story += _signatures(data, s)
        story.append(PageBreak())
    story += _annex(data, s)
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buffer.getvalue()
