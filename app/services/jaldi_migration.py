"""Jaldi lead export → TEG CRM: pure parsing and mapping (no database).

The runner is ``scripts/import_jaldi.py``. Decisions (Phase 6, 6 Dec 2026):

- Every Jaldi lead is imported, including repeat enquiries by the same person; they are
  linked to one contact and flagged as duplicates (history is never dropped).
- Owners map by Jaldi user id. Raza Shahid's leads (2052) go to Abdul Basit; the
  original Jaldi agent is kept on the lead's "imported" timeline entry.
- All Jaldi tasks are imported as open tasks; all campaigns come in as Active.
- Notes are split into form answers (two formats: ``key: value`` from 2025 on,
  ``snake_key - value`` before), the Facebook source block and leftover free text.
"""

import ast
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from os import urandom

from app.services.form_answers import _KV_LINE

# Jaldi agent ids → TEG CRM usernames (2052 Raza Shahid: decision 6 Dec 2026, to Abdul Basit).
OWNER_BY_JALDI_ID = {999: "basit", 2052: "basit", 6394: "tehreem"}
JALDI_AGENT = re.compile(r"^'?(\d+)-(.+?)'?$")

# Jaldi campaigns that are the same as a campaign already running in TEG CRM.
SAME_CAMPAIGN = {
    "Caribbean Dec26": "Caribbean - Dec26",
    "Website - Contact Us": "Website – Contact",
}

_FB_MARKER = re.compile(r"^\s*-*\s*facebook source information\s*:?\s*$", re.I)
# Old (2024) form lines: snake_case question keys only, so "Called - no answer" stays a note.
_DASH_LINE = re.compile(r"^\s*(\S*_\S*|email|phone|city|created at) - (.*?)\s*$", re.I)
_RULE = re.compile(r"^\s*-{3,}\s*$")
_SOURCE_KEYS = {
    "ad name": "ad_name",
    "adset name": "adset_name",
    "campaign name": "campaign_name",
    "form name": "form_name",
    "created at": "created_at",
}


@dataclass
class NotesParts:
    """What a Jaldi Notes cell contains."""

    answers: dict[str, str] = field(default_factory=dict)
    ad_source: dict[str, str] = field(default_factory=dict)
    created_at: datetime | None = None
    rest: str | None = None
    facebook: bool = False


def parse_meta_time(value: str | None) -> datetime | None:
    """``2025-11-20T09:12:33+0000`` (Facebook) → aware datetime."""
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def parse_jaldi_time(value: str | None) -> datetime | None:
    """``2025-11-20 09:12:33 UTC`` or ``2026-01-04 10:00:00+05:00`` → aware datetime."""
    if not value or not value.strip():
        return None
    text = value.strip()
    if text.endswith(" UTC"):
        return datetime.strptime(text[:-4], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _clean_value(value: str) -> str:
    """Facebook answers come with underscores for spaces ("bachelors_degree")."""
    value = value.strip()
    if "_" in value and " " not in value and "@" not in value and not value.startswith("http"):
        value = value.replace("_", " ")
    return value


def parse_jaldi_notes(text: str | None) -> NotesParts:
    """Split a Jaldi Notes cell into form answers, the Facebook block and free text.

    A cell counts as a form only when at least two lines look like answers, so a
    note such as "Called: no answer" stays a note.
    """
    parts = NotesParts()
    if not text or not text.strip():
        return parts
    lines = text.replace("\r\n", "\n").split("\n")
    body: list[str] = []
    in_source = False
    for line in lines:
        if _FB_MARKER.match(line):
            in_source, parts.facebook = True, True
            continue
        if in_source:
            match = _KV_LINE.match(line)
            if match and match.group(1).strip().lower() in _SOURCE_KEYS:
                parts.ad_source[_SOURCE_KEYS[match.group(1).strip().lower()]] = match.group(2)
            continue
        body.append(line)

    answers: dict[str, str] = {}
    rest: list[str] = []
    form_lines = 0
    for line in body:
        if not line.strip() or _RULE.match(line):
            continue
        dash = _DASH_LINE.match(line)
        colon = None if dash else _KV_LINE.match(line)
        match = dash or colon
        if match and match.group(2).strip():
            key, value = match.group(1).strip(), match.group(2).strip()
            form_lines += 1
            if key.lower() == "created at":
                parts.created_at = parse_meta_time(value)
            else:
                answers[key] = _clean_value(value)
        else:
            rest.append(line.strip())
    if form_lines < 2:  # not a form: keep the whole cell as a note
        parts.rest = "\n".join(line.strip() for line in body if line.strip()) or None
        return parts
    parts.answers = answers
    parts.rest = "\n".join(rest) or None
    if parts.created_at is None:
        parts.created_at = parse_meta_time(parts.ad_source.get("created_at"))
    return parts


def parse_labels(value: str | None) -> list[str]:
    """``['Cold', 'Lost']`` (Python list repr) → ["Cold", "Lost"] (trimmed)."""
    if not value or not value.strip():
        return []
    try:
        items = ast.literal_eval(value.strip())
    except (ValueError, SyntaxError):
        items = [value]
    if isinstance(items, str):
        items = [items]
    return [str(item).strip() for item in items if str(item).strip()]


def parse_agent(value: str | None) -> tuple[int, str] | None:
    """``'999-Abdul Basit'`` → (999, "Abdul Basit")."""
    match = JALDI_AGENT.match((value or "").strip())
    return (int(match.group(1)), match.group(2).strip()) if match else None


@dataclass(frozen=True)
class CampaignProfile:
    """What a Jaldi campaign name says about the campaign."""

    source: str
    campaign_type: str
    program: str | None
    markets: tuple[str, ...]


# Most specific first: "CBI/RBI" before "Caribbean", "IFV" before "UK Innovator".
_PROGRAMS = (
    (re.compile(r"CBI/RBI", re.I), "Citizenship / Residency by Investment"),
    (re.compile(r"caribbean", re.I), "Caribbean Citizenship by Investment"),
    (re.compile(r"\bIFV\b", re.I), "UK Innovator Founder Visa"),
    (re.compile(r"UK Innovator", re.I), "UK Innovator"),
    (re.compile(r"Business Formation", re.I), "UK Business Formation"),
    (re.compile(r"latvia", re.I), "Latvia Golden Visa"),
    (re.compile(r"EB-?5", re.I), "USA EB-5 Investor"),
    (re.compile(r"\bD2\b|-D2-", re.I), "Portugal D2 Entrepreneur Visa"),
    (re.compile(r"\bSUV\b", re.I), "Canada Start-up Visa"),
    (re.compile(r"skilled", re.I), "Canada Skilled Immigration"),
    (re.compile(r"student", re.I), "Student Visa"),
)
_MIXED = re.compile(r"CAN/E2|mixed", re.I)  # several programmes in one campaign
_E2 = re.compile(r"\bE-?2\b", re.I)
_MARKETS = (
    (re.compile(r"\bLHE\b|lahore|\bLHR\b", re.I), "Lahore"),
    (re.compile(r"\bISL\b|islamabad", re.I), "Islamabad"),
    (re.compile(r"doha|qatar", re.I), "Doha"),
    (re.compile(r"\bKSA\b", re.I), "KSA"),
    (re.compile(r"\bUAE\b", re.I), "UAE"),
)


def campaign_profile(name: str) -> CampaignProfile:
    """Source, type, programme and markets from a Jaldi campaign name."""
    lowered = name.lower()
    if lowered.startswith("website"):
        source, kind = "webhook", "website"
    elif "event" in lowered:
        source, kind = "event", "event"
    elif "whatsapp" in lowered:
        source, kind = "whatsapp", "manual"
    elif "manual" in lowered:
        source, kind = "manual", "manual"
    else:
        source, kind = "facebook", "paid_social"
    program = None
    if not _MIXED.search(name):
        program = next((p for pattern, p in _PROGRAMS if pattern.search(name)), None)
        if program is None and _E2.search(name):
            program = "USA E-2 Treaty Investor"
    markets = tuple(m for pattern, m in _MARKETS if pattern.search(name))
    return CampaignProfile(source, kind, program, markets)


def lead_source(campaign: str | None, notes: NotesParts, raw_notes: str) -> str:
    """The lead's source (the export has no source column; rules in jaldi-export-analysis §5)."""
    if notes.facebook:
        return "facebook"
    if "tiktok" in raw_notes.lower():
        return "tiktok"
    name = (campaign or "").strip()
    if not name:
        return "manual"
    profile = campaign_profile(name)
    if profile.source in ("webhook", "event", "manual", "whatsapp"):
        return profile.source
    return "csv"  # older uploads into paid campaigns, before Jaldi's Facebook integration


def uuid7(at: datetime) -> uuid.UUID:
    """A UUIDv7 for ``at`` (time-ordered like the database's ``uuidv7()`` default)."""
    millis = int(at.timestamp() * 1000) & ((1 << 48) - 1)
    rand = int.from_bytes(urandom(10), "big")
    value = (millis << 80) | (0x7 << 76) | ((rand >> 64) & 0xFFF) << 64
    value |= (0b10 << 62) | (rand & ((1 << 62) - 1))
    return uuid.UUID(int=value)
