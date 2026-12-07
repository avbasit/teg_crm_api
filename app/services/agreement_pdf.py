"""Agreement and Annex 1 PDFs (ReportLab, pure Python, so it runs on Vercel).

A template is an ordered list of clauses, each tagged ``always``, ``company`` or
``individual``. Clause text can use merge fields such as ``{legal_name}``; unknown
fields are left as written. Every page carries the agreement reference in its footer.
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
    KeepTogether,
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

    @property
    def rate_text(self) -> str:
        """``12.5%``, ``USD 1,500.00`` or ``To be agreed``."""
        if self.rate_type is None or self.rate_value is None:
            return "To be agreed"
        if self.rate_type == "percent":
            return f"{self.rate_value.normalize():f}%"
        return f"{self.currency or ''} {self.rate_value:,.2f}".strip()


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
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=9, leading=12, spaceAfter=0),
        "cellb": ParagraphStyle(
            "cellb", parent=body, fontName="Helvetica-Bold", fontSize=9, leading=12, spaceAfter=0
        ),
        "small": ParagraphStyle("small", parent=body, fontSize=8.5, leading=12, textColor=MUTED),
    }


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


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


def _signatures(data: AgreementData, s: dict[str, ParagraphStyle]) -> KeepTogether:
    company = data.partner_type == "company"
    partner_name = data.fields.get("legal_name", "")
    signer = data.fields.get("signatory_name", "") if company else partner_name
    cells = [
        [
            _p("For TEG Consultancy", s["cellb"]),
            _p(f"For {partner_name}" if company else "The Collaborator", s["cellb"]),
        ],
        [
            _p("Signature: ______________________", s["cell"]),
            _p("Signature: ______________________", s["cell"]),
        ],
        [_p("Name: __________________________", s["cell"]), _p(f"Name: {signer}", s["cell"])],
        [
            _p("Date: ___________________________", s["cell"]),
            _p("Date: ___________________________", s["cell"]),
        ],
    ]
    table = Table(cells, colWidths=["50%", "50%"])
    table.setStyle(
        TableStyle([("TOPPADDING", (0, 0), (-1, -1), 9), ("VALIGN", (0, 0), (-1, -1), "TOP")])
    )
    return KeepTogether([Spacer(1, 10), _p("Signatures", s["h"]), table])


def _annex(data: AgreementData, s: dict[str, ParagraphStyle]) -> list[Any]:
    label = (
        "Annex 1 - Commissions"
        if data.annex_version == 1
        else f"Annex 1 - Commissions (amendment {data.annex_version})"
    )
    story: list[Any] = [
        _p(label, s["title"]),
        _p(f"{data.engagement_label} · Agreement {data.reference}", s["sub"]),
        _p(
            "TEG pays the commissions below for clients registered under this agreement. "
            "These rates are fixed for this annex version; "
            "a later change is made by a signed amendment.",
            s["body"],
        ),
        Spacer(1, 6),
    ]
    rows = [[_p("Programme", s["cellb"]), _p("Commission", s["cellb"]), _p("Notes", s["cellb"])]]
    rows += [
        [_p(r.program_name, s["cell"]), _p(r.rate_text, s["cell"]), _p(r.notes or "", s["cell"])]
        for r in data.annex
    ]
    if len(rows) == 1:
        rows.append([_p("No programmes selected", s["cell"]), _p("", s["cell"]), _p("", s["cell"])])
    table = Table(rows, colWidths=[62 * mm, 38 * mm, None], repeatRows=1)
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
    story += [table, _signatures(data, s)]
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
        story += [
            _p(data.title, s["title"]),
            _p(
                f"Reference {data.reference} · Version {data.version} · "
                f"{data.generated_on:%d %B %Y}",
                s["sub"],
            ),
            _details_table(data, s),
            Spacer(1, 10),
        ]
        for number, clause in enumerate(clauses_for(data.clauses, data.partner_type), start=1):
            heading = clause.get("heading") or ""
            story.append(_p(f"{number}. {heading}" if heading else f"{number}.", s["h"]))
            story.append(_p(merge(str(clause.get("text", "")), data.fields), s["body"]))
        story.append(_p("Annex 1 (Commissions) forms part of this agreement.", s["small"]))
        story.append(_signatures(data, s))
        story.append(PageBreak())
    story += _annex(data, s)
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buffer.getvalue()
