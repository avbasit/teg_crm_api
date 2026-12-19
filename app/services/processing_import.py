"""Processing P2: import TEG's files in progress from the processing sheet.

The sheet (one tab per programme) looks like this::

    row 1:   .  .  .  .  .  | stage 1 | stage 2 | ...      <- stage names
    row 2:   File Number | Client Source | Processing Staff
    block:   1 | TEG | Abdul Basit | Client Name   | <name>  | Completed | Not Needed | ...
                                   | Client Number | <phone>
                                   | Client Email  | <email>
                                   | Spouse Name   | <name>  | (the spouse's own statuses)
                                   | Child 1       | <name>
                                   | Family        | Spouse and 4 Children

Each block is one file. The main applicant's statuses (on the client name, number or email
rows) say where the file is: ``Completed`` = done, ``Not Needed`` = skipped, anything else
(Awaiting, Call Scheduled, blank) = not done yet. The file sits at the first stage that is
neither done nor skipped. Dependants become applicants; their own statuses are not imported
(documents per applicant come in P3).

Matching:

* tab -> programme: by code or name (``--map "Tab=CODE"`` in the script overrides);
* stage columns -> the programme's current stage list: same name, or a close spelling
  ("File Preperation" -> "File preparation"); unmatched columns are listed and ignored;
* client -> lead: by phone or email (a won lead first); the file then carries the lead's
  owner (sales owner), partner and office, like opening a file from a lead;
* Processing Staff -> case manager: a user with that name who can work on processing files.

Imported files open today (the sheet has no dates), at their current stage, with earlier
stages marked done. Stage rules do not run (no task floods). Re-running skips files already
imported (``legacy_ref`` = "<tab> #<file number>"). The caller commits or rolls back.
"""

import difflib
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import normalise_phone
from app.models.configuration import LeadStatus, Program
from app.models.identity import RoleMenuPermission, User
from app.models.leads import Activity, Contact, Lead
from app.models.processing import (
    Applicant,
    FileActivity,
    ProcessingFile,
    StageMove,
    StageTemplate,
    TemplateStage,
)
from app.repositories.audit_repository import add_audit_log
from app.services import processing_rules
from app.services.intake_service import now_utc
from app.services.processing_service import CLOSED, MENU, _next_number
from app.services.stage_template_service import current_template

DONE = {"completed", "complete", "done", "yes"}
SKIPPED = {"not needed", "not required", "not applicable", "n/a", "na", "skipped"}
MAIN_LABELS = {
    "client name": "name",
    "name": "name",
    "main applicant": "name",
    "client number": "phone",
    "client phone": "phone",
    "phone": "phone",
    "mobile": "phone",
    "whatsapp": "phone",
    "client email": "email",
    "email": "email",
}
DEPENDANT_LABELS = (
    (re.compile(r"^(spouse|wife|husband)( name)?$"), "spouse"),
    (re.compile(r"^(child|son|daughter)( ?\d+)?( name)?$"), "child"),
    (re.compile(r"^(parent|father|mother)( ?\d+)?( name)?$"), "parent"),
    (re.compile(r"^(sibling|brother|sister)( ?\d+)?( name)?$"), "sibling"),
)
SIMILAR = 0.8
"""How close a column name must be to a stage name to match it (difflib ratio)."""


def norm(value: Any) -> str:
    """Lower-case text with single spaces ("" for blanks)."""
    if value is None:
        return ""
    return " ".join(str(value).casefold().split())


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = " ".join(str(value).split())
    return text or None


# --- Parsing ----------------------------------------------------------------------------------


@dataclass
class Dependant:
    """A dependant named in a block."""

    name: str
    relationship: str


@dataclass
class SheetFile:
    """One block of the sheet: one file."""

    row: int
    """Spreadsheet row where the block starts (1-based)."""
    serial: str
    source: str | None
    staff: str | None
    client_name: str | None = None
    phone: str | None = None
    email: str | None = None
    dependants: list[Dependant] = field(default_factory=list)
    family: str | None = None
    statuses: dict[str, str] = field(default_factory=dict)
    """Stage column name -> the main applicant's status in it."""


@dataclass
class Sheet:
    """One tab: a programme's files."""

    title: str
    stage_columns: list[str]
    files: list[SheetFile]
    problems: list[str] = field(default_factory=list)


def parse_sheet(title: str, rows: list[list[Any]]) -> Sheet:
    """Read one tab (rows of cell values, top row first) into blocks."""
    sheet = Sheet(title=title.strip(), stage_columns=[], files=[])
    label_col = next(
        (i for row in rows for i, cell in enumerate(row) if MAIN_LABELS.get(norm(cell)) == "name"),
        None,
    )
    meta_row = next(
        (r for r, row in enumerate(rows) if any(norm(c) == "file number" for c in row)), None
    )
    if label_col is None or meta_row is None:
        sheet.problems.append("No 'File Number' row or 'Client Name' label found: tab skipped.")
        return sheet
    meta = [norm(c) for c in rows[meta_row]]
    number_col = meta.index("file number")
    source_col = meta.index("client source") if "client source" in meta else None
    staff_col = next(
        (i for i, c in enumerate(meta) if c in ("processing staff", "case manager", "staff")),
        None,
    )
    value_col = label_col + 1
    header_rows = rows[: meta_row + 1]
    header = max(
        header_rows,
        key=lambda row: sum(1 for c in row[value_col + 1 :] if _text(c)),
    )
    columns = {i: _text(c) for i, c in enumerate(header) if i > value_col and _text(c)}
    sheet.stage_columns = [name for name in columns.values() if name]

    current: SheetFile | None = None
    for r in range(meta_row + 1, len(rows)):
        row = list(rows[r]) + [None] * (len(header) - len(rows[r]))
        if _text(row[number_col]):
            current = SheetFile(
                row=r + 1,
                serial=_text(row[number_col]) or "",
                source=_text(row[source_col]) if source_col is not None else None,
                staff=_text(row[staff_col]) if staff_col is not None else None,
            )
            sheet.files.append(current)
        if current is None:
            continue
        label, value = norm(row[label_col]), _text(row[value_col])
        role = MAIN_LABELS.get(label)
        if role == "name":
            current.client_name = current.client_name or value
        elif role == "phone":
            current.phone = current.phone or value
        elif role == "email":
            current.email = current.email or value
        elif label == "family":
            current.family = value
        else:
            relationship = next((rel for rx, rel in DEPENDANT_LABELS if rx.match(label)), None)
            if relationship and value:
                current.dependants.append(Dependant(name=value, relationship=relationship))
        if role is not None or not label:  # the main applicant's rows carry the file's statuses
            for col, name in columns.items():
                status = _text(row[col]) if col < len(row) else None
                if status and name not in current.statuses:
                    current.statuses[name] = status
    return sheet


# --- Matching ---------------------------------------------------------------------------------


def match_stages(
    columns: list[str], stages: list[TemplateStage]
) -> dict[str, tuple[TemplateStage | None, str]]:
    """Column -> (stage, how): ``exact``, ``similar`` or ``unmatched``."""
    by_name = {norm(s.name): s for s in stages}
    result: dict[str, tuple[TemplateStage | None, str]] = {}
    used: set[uuid.UUID] = set()
    for column in columns:
        stage = by_name.get(norm(column))
        if stage is not None:
            result[column] = (stage, "exact")
            used.add(stage.id)
    for column in columns:
        if column in result:
            continue
        free = [name for name, s in by_name.items() if s.id not in used]
        close = difflib.get_close_matches(norm(column), free, n=1, cutoff=SIMILAR)
        if close:
            stage = by_name[close[0]]
            used.add(stage.id)
            result[column] = (stage, "similar")
        else:
            result[column] = (None, "unmatched")
    return result


@dataclass
class Placement:
    """Where a file sits in its stage list."""

    current: TemplateStage
    done: list[TemplateStage]
    skipped: list[TemplateStage]
    sheet_status: str | None
    """The sheet's status at the current stage (e.g. "Call Scheduled")."""
    all_done: bool
    done_after_current: list[str]


def place(
    file: SheetFile,
    stages: list[TemplateStage],
    mapping: dict[str, tuple[TemplateStage | None, str]],
) -> Placement:
    """The current stage: the first stage in the sheet that is neither done nor skipped."""
    status_by_stage: dict[uuid.UUID, str] = {}
    for column, status in file.statuses.items():
        stage, _ = mapping.get(column, (None, "unmatched"))
        if stage is not None:
            status_by_stage[stage.id] = status
    in_sheet = {stage.id for stage, _ in mapping.values() if stage is not None}
    done: list[TemplateStage] = []
    skipped: list[TemplateStage] = []
    current: TemplateStage | None = None
    for stage in stages:
        if stage.id not in in_sheet:
            continue
        status = norm(status_by_stage.get(stage.id))
        if current is None and status in DONE:
            done.append(stage)
        elif current is None and status in SKIPPED:
            skipped.append(stage)
        elif current is None:
            current = stage
    all_done = current is None
    if current is None:
        current = stages[-1]
    later = [
        s.name
        for s in stages
        if s.position > current.position and norm(status_by_stage.get(s.id)) in DONE
    ]
    return Placement(
        current=current,
        done=[s for s in done if s.id != current.id],
        skipped=skipped,
        sheet_status=status_by_stage.get(current.id),
        all_done=all_done,
        done_after_current=later,
    )


def same_person(a: str | None, b: str | None) -> bool:
    """Same first name, or two words in common (a shared phone or email alone isn't enough)."""
    first, second = norm(a).split(), norm(b).split()
    if not first or not second:
        return False
    return first[0] == second[0] or len(set(first) & set(second)) >= 2


def phone_e164(value: str | None) -> str | None:
    """A phone in the sheet as E.164 (numbers like 9233... are taken as international)."""
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    candidates = [value]
    if not value.strip().startswith("+") and len(digits) >= 11 and not digits.startswith("0"):
        candidates.insert(0, f"+{digits}")
    for candidate in candidates:
        phone = normalise_phone(candidate)
        if phone and phone.e164:
            return phone.e164
    return None


async def match_program(
    session: AsyncSession, organization_id: uuid.UUID, title: str, overrides: dict[str, str]
) -> tuple[Program | None, str]:
    """The programme a tab is for, and how it was found."""
    programs = (
        await session.scalars(select(Program).where(Program.organization_id == organization_id))
    ).all()
    wanted = overrides.get(norm(title))
    if wanted:
        found = [
            p for p in programs if norm(p.code) == norm(wanted) or norm(p.name) == norm(wanted)
        ]
        return (
            (found[0], "mapped") if found else (None, f"--map names '{wanted}': no such programme")
        )
    exact = [p for p in programs if norm(title) in (norm(p.code), norm(p.name))]
    if exact:
        return exact[0], "exact"
    words = norm(title).split()
    found = [p for p in programs if all(w in norm(p.name).split() for w in words)]
    with_stages = set(
        (
            await session.scalars(
                select(StageTemplate.program_id)
                .join(TemplateStage, TemplateStage.template_id == StageTemplate.id)
                .where(StageTemplate.is_current.is_(True))
            )
        ).all()
    )
    if len(found) > 1:
        found = [p for p in found if p.is_active and p.id in with_stages] or found
    if len(found) == 1:
        return found[0], "name"
    if not found:
        return None, "no programme matches the tab name"
    return None, "several programmes match: " + ", ".join(sorted(p.code for p in found))


async def _staff(session: AsyncSession, organization_id: uuid.UUID) -> dict[str, User]:
    """Users who can work on processing files, by full name and username (lower-case)."""
    roles = select(RoleMenuPermission.role_id).where(
        RoleMenuPermission.menu_key == MENU, RoleMenuPermission.can_edit.is_(True)
    )
    users = (
        await session.scalars(
            select(User).where(
                User.organization_id == organization_id,
                User.status == "active",
                User.archived_at.is_(None),
                or_(User.role_id.in_(roles), User.second_role_id.in_(roles)),
            )
        )
    ).unique()
    staff: dict[str, User] = {}
    for user in users:
        staff.setdefault(norm(user.full_name), user)
        staff.setdefault(norm(user.username), user)
    return staff


async def _find_lead(
    session: AsyncSession,
    organization_id: uuid.UUID,
    program_id: uuid.UUID,
    phone: str | None,
    email: str | None,
) -> Lead | None:
    """The client's lead: won first, then on this programme, then the newest."""
    conditions = []
    if phone:
        conditions.append(Lead.phone_e164 == phone)
    if email:
        conditions.append(func.lower(Lead.email) == email.lower())
    if not conditions:
        return None
    return await session.scalar(
        select(Lead)
        .join(LeadStatus, LeadStatus.id == Lead.status_id)
        .where(Lead.organization_id == organization_id, Lead.deleted_at.is_(None), or_(*conditions))
        .order_by(
            LeadStatus.is_won.desc(), (Lead.program_id == program_id).desc(), Lead.created_at.desc()
        )
        .limit(1)
    )


async def _find_contact(
    session: AsyncSession, organization_id: uuid.UUID, phone: str | None, email: str | None
) -> Contact | None:
    conditions = []
    if phone:
        conditions.append(Contact.phone_e164 == phone)
    if email:
        conditions.append(func.lower(Contact.email) == email.lower())
    if not conditions:
        return None
    return await session.scalar(
        select(Contact)
        .where(Contact.organization_id == organization_id, or_(*conditions))
        .order_by(Contact.created_at)
        .limit(1)
    )


# --- Import -----------------------------------------------------------------------------------


@dataclass
class Report:
    """What the import did (or would do), with no client names, phones or emails."""

    counts: Counter[str] = field(default_factory=Counter)
    sheets: list[dict[str, Any]] = field(default_factory=list)

    def markdown(self, applied: bool) -> str:
        """The reconciliation report."""
        lines = [
            "# Processing files import: " + ("applied" if applied else "dry run (nothing saved)"),
            "",
            "| | Files |",
            "|---|---|",
        ]
        labels = {
            "blocks": "Files in the sheet",
            "created": "Files " + ("created" if applied else "to create"),
            "skipped_imported": "Already imported (skipped)",
            "skipped_open_file": "Client already has an open file on the programme (skipped)",
            "skipped_no_name": "No client name (skipped)",
            "skipped_tab": "On a tab that couldn't be matched (skipped)",
            "lead_matched": "Linked to an existing lead",
            "contact_reused": "No lead, linked to an existing contact",
            "contact_new": "No lead or contact: new contact",
            "case_manager": "Case manager matched",
            "no_case_manager": "No case manager (name not found)",
            "dependants": "Dependants added as applicants",
            "all_done": "Every stage done (check and close)",
        }
        for key, label in labels.items():
            lines.append(f"| {label} | {self.counts.get(key, 0)} |")
        for sheet in self.sheets:
            lines += ["", f"## Tab: {sheet['title']}", ""]
            lines.append(f"Programme: {sheet['programme']}")
            if sheet.get("columns"):
                lines += ["", "| Sheet column | Stage | Match |", "|---|---|---|"]
                for column, stage, how in sheet["columns"]:
                    lines.append(f"| {column} | {stage or '—'} | {how} |")
            if sheet.get("at_stage"):
                lines += ["", "| Current stage | Files |", "|---|---|"]
                for stage, count in sheet["at_stage"].items():
                    lines.append(f"| {stage} | {count} |")
            if sheet.get("notes"):
                lines += ["", "Notes (sheet rows):", ""]
                lines += [f"- {note}" for note in sheet["notes"]]
        return "\n".join(lines) + "\n"


async def import_sheets(
    session: AsyncSession,
    actor: User,
    sheets: list[Sheet],
    *,
    program_map: dict[str, str] | None = None,
) -> Report:
    """Create the files (the caller commits, or rolls back for a dry run)."""
    report = Report()
    organization_id = actor.organization_id
    overrides = {norm(k): v for k, v in (program_map or {}).items()}
    staff = await _staff(session, organization_id)
    now = now_utc()
    for sheet in sheets:
        info: dict[str, Any] = {"title": sheet.title, "notes": list(sheet.problems)}
        report.sheets.append(info)
        report.counts["blocks"] += len(sheet.files)
        program, how = await match_program(session, organization_id, sheet.title, overrides)
        template = await current_template(session, program.id) if program else None
        if program is None or template is None or not template.stages:
            info["programme"] = (
                f"not matched ({how})" if program is None else f"{program.name}: no stage list"
            )
            report.counts["skipped_tab"] += len(sheet.files)
            continue
        info["programme"] = f"{program.name} ({program.code}, matched by {how})"
        stages = list(template.stages)
        mapping = match_stages(sheet.stage_columns, stages)
        info["columns"] = [
            (column, stage.name if stage else None, how) for column, (stage, how) in mapping.items()
        ]
        unmatched = [c for c, (s, _) in mapping.items() if s is None]
        if len(unmatched) == len(mapping):
            info["notes"].append(
                "No column matches the programme's stages: tab skipped. Check the stage names "
                "in Settings › Processing Stages, or --map the tab to another programme."
            )
            report.counts["skipped_tab"] += len(sheet.files)
            continue
        if unmatched:
            info["notes"].append("Columns not in the stage list, ignored: " + ", ".join(unmatched))
        missing = [
            s.name for s in stages if s.id not in {st.id for st, _ in mapping.values() if st}
        ]
        if missing:
            info["notes"].append("Stages with no column (treated as passed): " + ", ".join(missing))
        at_stage: Counter[str] = Counter()
        for block in sheet.files:
            legacy_ref = f"{sheet.title} #{block.serial}"
            where = f"row {block.row}"
            if not block.client_name:
                report.counts["skipped_no_name"] += 1
                info["notes"].append(f"{where}: no client name, skipped")
                continue
            if await session.scalar(
                select(ProcessingFile.id).where(
                    ProcessingFile.organization_id == organization_id,
                    ProcessingFile.legacy_ref == legacy_ref,
                )
            ):
                report.counts["skipped_imported"] += 1
                continue
            phone, email = phone_e164(block.phone), (block.email or "").strip().lower() or None
            if block.phone and phone is None:
                info["notes"].append(f"{where}: phone number not recognised")
            lead = await _find_lead(session, organization_id, program.id, phone, email)
            if lead is not None and not same_person(lead.full_name, block.client_name):
                info["notes"].append(
                    f"{where}: the phone/email belongs to a lead with another name; not linked"
                )
                lead = None
            if lead is not None:
                existing = await session.scalar(
                    select(ProcessingFile.file_number).where(
                        ProcessingFile.lead_id == lead.id,
                        ProcessingFile.program_id == program.id,
                        ProcessingFile.status.not_in(CLOSED),
                    )
                )
                if existing:
                    report.counts["skipped_open_file"] += 1
                    info["notes"].append(f"{where}: client already has open file {existing}")
                    continue
            placement = place(block, stages, mapping)
            file = await _create(
                session,
                actor,
                program,
                template,
                block,
                legacy_ref=legacy_ref,
                lead=lead,
                phone=phone,
                email=email,
                case_manager=staff.get(norm(block.staff)) if block.staff else None,
                placement=placement,
                now=now,
                report=report,
                notes=info["notes"],
                where=where,
            )
            at_stage[placement.current.name] += 1
            report.counts["created"] += 1
            if placement.all_done:
                report.counts["all_done"] += 1
                info["notes"].append(f"{where}: every stage done; {file.file_number} left active")
            if placement.done_after_current:
                info["notes"].append(
                    f"{where}: at {placement.current.name}, but later stage(s) marked done: "
                    + ", ".join(placement.done_after_current)
                )
            if block.source and "b2b" in norm(block.source) and file.partner_id is None:
                info["notes"].append(
                    f"{where}: B2B partner client, but no partner found ({file.file_number})"
                )
        info["at_stage"] = dict(
            sorted(
                at_stage.items(), key=lambda kv: next(s.position for s in stages if s.name == kv[0])
            )
        )
    return report


async def _create(
    session: AsyncSession,
    actor: User,
    program: Program,
    template: StageTemplate,
    block: SheetFile,
    *,
    legacy_ref: str,
    lead: Lead | None,
    phone: str | None,
    email: str | None,
    case_manager: User | None,
    placement: Placement,
    now: datetime,
    report: Report,
    notes: list[str],
    where: str,
) -> ProcessingFile:
    organization_id = actor.organization_id
    client_name = " ".join((block.client_name or "").split())
    contact: Contact | None = None
    if lead is not None:
        report.counts["lead_matched"] += 1
        contact = await session.get(Contact, lead.contact_id) if lead.contact_id else None
    else:
        contact = await _find_contact(session, organization_id, phone, email)
        if contact is not None and not same_person(contact.full_name, client_name):
            notes.append(f"{where}: the phone/email belongs to another contact; new contact made")
            contact = None
        report.counts["contact_reused" if contact else "contact_new"] += 1
    if contact is None:
        contact = Contact(
            organization_id=organization_id,
            full_name=lead.full_name if lead else client_name,
            phone_e164=phone,
            email=email,
        )
        session.add(contact)
        await session.flush()
        if lead is not None:
            lead.contact_id = contact.id
    if case_manager is not None:
        report.counts["case_manager"] += 1
    else:
        report.counts["no_case_manager"] += 1
        if block.staff:
            notes.append(
                f"{where}: '{block.staff}' isn't a user who can work on processing files; "
                "no case manager set"
            )
    owner = await session.get(User, lead.owner_user_id) if lead and lead.owner_user_id else None
    office_id = (owner.staff_location_id if owner else None) or (
        case_manager.staff_location_id if case_manager else None
    )
    file = ProcessingFile(
        organization_id=organization_id,
        file_number=await _next_number(session, organization_id, program, now),
        program_id=program.id,
        stage_template_id=template.id,
        current_stage_id=placement.current.id,
        stage_entered_at=now,
        status="active",
        office_id=office_id,
        lead_id=lead.id if lead else None,
        contact_id=contact.id,
        client_name=client_name,
        sales_owner_user_id=lead.owner_user_id if lead else None,
        case_manager_user_id=case_manager.id if case_manager else None,
        partner_id=lead.partner_id if lead else None,
        priority="normal",
        opened_at=now,
        created_by_user_id=actor.id,
        deal_won_at=await processing_rules.deal_won_at(session, lead.id, now) if lead else None,
        legacy_ref=legacy_ref,
    )
    session.add(file)
    await session.flush()
    await processing_rules.enter_stage(session, file, placement.current, actor.id, now, rules=False)
    session.add(
        Applicant(
            file_id=file.id, contact_id=contact.id, full_name=client_name, relationship_="main"
        )
    )
    for order, dependant in enumerate(block.dependants, start=1):
        session.add(
            Applicant(
                file_id=file.id,
                full_name=dependant.name,
                relationship_=dependant.relationship,
                sort_order=order,
            )
        )
        report.counts["dependants"] += 1
    # Earlier stages count as done; the order is kept with microsecond steps.
    for step, stage in enumerate([*placement.done, placement.current]):
        session.add(
            StageMove(
                file_id=file.id,
                to_stage_id=stage.id,
                kind="imported",
                moved_by_user_id=actor.id,
                moved_at=now + timedelta(microseconds=step),
                comment="From the processing sheet" if stage.id == placement.current.id else None,
            )
        )
    session.add(
        FileActivity(
            file_id=file.id,
            user_id=actor.id,
            type="imported",
            body=f"Family: {block.family}" if block.family else None,
            meta={
                "source": "processing sheet",
                "sheet": legacy_ref,
                "file_number": file.file_number,
                "stage": placement.current.name,
                "done": [s.name for s in placement.done],
                "not_needed": [s.name for s in placement.skipped],
                "sheet_status": placement.sheet_status,
                "client_source": block.source,
            },
            occurred_at=now,
        )
    )
    if lead is not None:
        session.add(
            Activity(
                organization_id=organization_id,
                lead_id=lead.id,
                user_id=actor.id,
                type="processing_file_opened",
                occurred_at=now,
                meta={
                    "file_id": str(file.id),
                    "file_number": file.file_number,
                    "programme": program.name,
                    "imported": True,
                },
            )
        )
    add_audit_log(
        session,
        organization_id=organization_id,
        actor_user_id=actor.id,
        entity_type="processing_file",
        entity_id=file.id,
        action="file_imported",
        changes={
            "file_number": file.file_number,
            "programme": program.name,
            "sheet": legacy_ref,
            "stage": placement.current.name,
            "lead_id": str(lead.id) if lead else None,
        },
        request=None,
    )
    return file
