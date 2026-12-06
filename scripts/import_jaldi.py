"""Import a Jaldi lead export into TEG CRM (Phase 6 migration).

Usage (from the repo root; DATABASE_URL from .env or the environment):
    uv run python scripts/import_jaldi.py "<export.csv>"                 # dry run, rolled back
    uv run python scripts/import_jaldi.py "<export.csv>" --apply         # writes
    uv run python scripts/import_jaldi.py "<export.csv>" --report r.md   # also save the report

Everything runs in one transaction: a dry run computes the full result and the
reconciliation report, then rolls back. Re-running is safe: leads whose Jaldi id is
already in TEG CRM are skipped. The report contains counts only (no names, phones or
emails), so it can be shared.

Mapping rules are in app/services/jaldi_migration.py and docs/jaldi-migration.md.
"""

# ruff: noqa: E501  (one-off migration script: long SQL and column lists read better unwrapped)

import argparse
import asyncio
import collections
import csv
import json
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
load_dotenv(REPO / ".env")

from app.core.database import to_asyncpg_url  # noqa: E402
from app.core.phone import normalise_phone  # noqa: E402
from app.services.form_answers import CANONICAL_FIELDS, AliasMap, normalise_key  # noqa: E402
from app.services.jaldi_migration import (  # noqa: E402
    OWNER_BY_JALDI_ID,
    SAME_CAMPAIGN,
    campaign_profile,
    lead_source,
    parse_agent,
    parse_jaldi_notes,
    parse_jaldi_time,
    parse_labels,
    uuid7,
)

csv.field_size_limit(2**31 - 1)
EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
SAME_ENQUIRY_WINDOW = timedelta(hours=6)
CONTACTED_STATUSES_EXCLUDED = {"not_contacted", "unprocessed"}


@dataclass
class Person:
    """One contact: an existing CRM contact or a new one, with all their enquiries."""

    contact_id: uuid.UUID
    is_new: bool
    full_name: str
    phone_e164: str | None
    email: str | None
    city: str | None
    created_at: datetime
    leads: list[tuple[datetime, uuid.UUID]] = field(default_factory=list)


@dataclass
class Report:
    """Counts for the reconciliation report."""

    counts: collections.Counter = field(default_factory=collections.Counter)
    jaldi_status: collections.Counter = field(default_factory=collections.Counter)
    jaldi_campaign: collections.Counter = field(default_factory=collections.Counter)
    jaldi_owner: collections.Counter = field(default_factory=collections.Counter)
    campaigns_created: list[tuple[str, str, str | None, str | None]] = field(default_factory=list)
    campaigns_joined: list[tuple[str, str]] = field(default_factory=list)
    unknown_labels: collections.Counter = field(default_factory=collections.Counter)
    filled: collections.Counter = field(default_factory=collections.Counter)
    sources: collections.Counter = field(default_factory=collections.Counter)


TYPE_CASTS = {
    "leads": {"source": "::lead_source", "form_answers": "::jsonb"},
    "tasks": {"type": "::task_type"},
    "activities": {"type": "::activity_type", "meta": "::jsonb"},
}


async def copy_rows(
    conn: asyncpg.Connection, table: str, *, records: list[tuple], columns: list[str]
) -> None:
    """Batched INSERT (asyncpg pipelines the rows).

    Works on Neon and on the local test database, which can't take COPY over its socket.
    """
    casts = TYPE_CASTS.get(table, {})
    values = ", ".join(f"${i}{casts.get(c, '')}" for i, c in enumerate(columns, 1))
    sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({values})"
    for start in range(0, len(records), 2000):
        await conn.executemany(sql, records[start : start + 2000])


def person_key(phone_e164: str | None, email: str | None, raw_phone: str | None) -> str:
    """How repeat enquiries are matched to one person (same order as the CRM: phone, email)."""
    if phone_e164:
        return f"p:{phone_e164}"
    if email:
        return f"e:{email}"
    return f"r:{re.sub(r'\D', '', raw_phone or '')}"


async def run(path: Path, apply: bool, report_path: Path | None) -> None:
    """Run the migration in one transaction; commit only with ``apply``."""
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig", newline="")))
    url = to_asyncpg_url(os.environ.get("DATABASE_URL_UNPOOLED") or os.environ["DATABASE_URL"])
    dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    host = urlsplit(dsn).hostname or "?"
    local = host in ("127.0.0.1", "localhost")
    print(f"{'APPLY' if apply else 'DRY RUN'} · {len(rows)} Jaldi rows · database host {host}")
    conn = await asyncpg.connect(dsn, ssl=False if local else "require", statement_cache_size=0)
    # Bulk copy needs a binary codec for citext (emails); its wire format is plain text.
    await conn.set_type_codec(
        "citext", schema="public", encoder=str.encode, decoder=bytes.decode, format="binary"
    )
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            report = await migrate(conn, rows, path.name)
        except BaseException:
            await tx.rollback()
            raise
        reconciliation = await reconcile(conn, report)
        if apply:
            await tx.commit()
        else:
            await tx.rollback()
    finally:
        conn.terminate() if local else await conn.close()
    text = render(report, reconciliation, path.name, apply)
    print(text)
    if report_path:
        report_path.write_text(text, encoding="utf-8")
        print(f"\nReport saved to {report_path}")


async def migrate(conn: asyncpg.Connection, rows: list[dict[str, str]], file_name: str) -> Report:
    """Create campaigns, contacts, leads and their history from the export rows."""
    report = Report()
    org_id = await conn.fetchval("SELECT id FROM organizations WHERE slug = 'teg'")
    statuses = {
        r["name"].lower(): (r["id"], r["reference"])
        for r in await conn.fetch(
            "SELECT id, name, reference FROM lead_statuses WHERE organization_id=$1", org_id
        )
    }
    labels = {
        r["name"].strip().lower(): r["id"]
        for r in await conn.fetch("SELECT id, name FROM labels WHERE organization_id=$1", org_id)
    }
    programs = {
        r["name"]: r["id"]
        for r in await conn.fetch("SELECT id, name FROM programs WHERE organization_id=$1", org_id)
    }
    markets = {
        r["name"]: r["id"]
        for r in await conn.fetch("SELECT id, name FROM markets WHERE organization_id=$1", org_id)
    }
    aliases = AliasMap({
        normalise_key(r["raw_key"]): r["canonical_field"]
        for r in await conn.fetch(
            "SELECT raw_key, canonical_field FROM form_field_aliases WHERE organization_id=$1", org_id
        )
        if r["canonical_field"] in CANONICAL_FIELDS
    })  # fmt: skip

    # Owners: Jaldi id → CRM user. Tehreem's account gets her Jaldi id (6394) on first run.
    users = {r["username"]: r for r in await conn.fetch(
        "SELECT id, username, legacy_jaldi_id FROM users WHERE organization_id=$1", org_id)}  # fmt: skip
    owner_ids: dict[int, uuid.UUID] = {}
    for jaldi_id, username in OWNER_BY_JALDI_ID.items():
        user = users.get(username)
        if user is None:
            raise SystemExit(f"User '{username}' (Jaldi {jaldi_id}) is missing in TEG CRM.")
        owner_ids[jaldi_id] = user["id"]
        own_account = jaldi_id != 2052  # Raza Shahid has no account; his leads go to Abdul Basit
        if own_account and user["legacy_jaldi_id"] is None:
            await conn.execute(
                "UPDATE users SET legacy_jaldi_id=$1 WHERE id=$2", jaldi_id, user["id"]
            )
            report.counts["users linked to their Jaldi id"] += 1

    imported = {
        r[0]
        for r in await conn.fetch(
            "SELECT legacy_jaldi_id FROM leads WHERE legacy_jaldi_id IS NOT NULL"
        )
    }

    # Campaigns: existing (by Jaldi name or the same-campaign list), else created Active.
    existing = {
        r["name"]: r["id"]
        for r in await conn.fetch(
            "SELECT id, name FROM campaigns WHERE organization_id=$1 AND deleted_at IS NULL", org_id
        )
    }
    by_legacy = {
        r["legacy_jaldi_name"]: r["id"]
        for r in await conn.fetch(
            "SELECT id, legacy_jaldi_name FROM campaigns WHERE legacy_jaldi_name IS NOT NULL AND deleted_at IS NULL"
        )
    }
    dated = collections.defaultdict(list)
    for row in rows:
        name = row["Campaign"].strip()
        if name:
            dated[name].append(parse_jaldi_time(row["Date Created"]))
    campaign_ids: dict[str, uuid.UUID] = {}
    for name, times in sorted(dated.items()):
        if name in by_legacy:
            campaign_ids[name] = by_legacy[name]
            continue
        target = SAME_CAMPAIGN.get(name)
        if target and target in existing:
            campaign_ids[name] = existing[target]
            await conn.execute(
                "UPDATE campaigns SET legacy_jaldi_name=$1 WHERE id=$2 AND legacy_jaldi_name IS NULL",
                name, existing[target],
            )  # fmt: skip
            report.campaigns_joined.append((name, target))
            continue
        profile = campaign_profile(name)
        market_id = markets.get(profile.markets[0]) if len(profile.markets) == 1 else None
        campaign_id = uuid7(min(times))
        await conn.execute(
            """INSERT INTO campaigns (id, organization_id, name, source, campaign_type, program_id, market,
                   market_id, status, assignment_strategy, last_lead_at, legacy_jaldi_name, created_at, updated_at)
               VALUES ($1,$2,$3,$4::lead_source,$5::campaign_type,$6,$7,$8,'active','round_robin',$9,$3,$10,$10)""",
            campaign_id, org_id, name, profile.source, profile.campaign_type,
            programs.get(profile.program) if profile.program else None,
            ", ".join(profile.markets) or None, market_id, max(times), min(times),
        )  # fmt: skip
        campaign_ids[name] = campaign_id
        report.campaigns_created.append(
            (name, profile.campaign_type, profile.program, ", ".join(profile.markets) or None)
        )

    # People already in the CRM (live leads since go-live of the website forms and Meta).
    people: dict[str, Person] = {}
    for c in await conn.fetch(
        "SELECT id, full_name, phone_e164, email::text AS email, city, created_at FROM contacts WHERE organization_id=$1",
        org_id,
    ):
        person = Person(
            c["id"], False, c["full_name"], c["phone_e164"], c["email"], c["city"], c["created_at"]
        )
        for key in {person_key(c["phone_e164"], None, None) if c["phone_e164"] else None,
                    person_key(None, c["email"], None) if c["email"] else None} - {None}:  # fmt: skip
            people.setdefault(key, person)
    crm_leads = collections.defaultdict(list)  # contact → live CRM leads (for same-enquiry merges)
    for lead in await conn.fetch(
        """SELECT id, contact_id, coalesce(source_created_at, created_at) AS at, owner_user_id
           FROM leads WHERE organization_id=$1 AND deleted_at IS NULL AND legacy_jaldi_id IS NULL""",
        org_id,
    ):
        crm_leads[lead["contact_id"]].append(dict(lead))
        for person in people.values():
            if person.contact_id == lead["contact_id"]:
                person.leads.append((lead["at"], lead["id"]))
                break

    lead_rows, label_rows, task_rows, activity_rows, assignment_rows, contact_rows = (
        [],
        [],
        [],
        [],
        [],
        [],
    )
    merges: list[tuple[uuid.UUID, dict]] = []
    pending: list[tuple[dict, Person]] = []

    for row in rows:
        jaldi_id = int(row["Lead ID"])
        status_name = row["Status"].strip()
        report.jaldi_status[status_name] += 1
        report.jaldi_campaign[row["Campaign"].strip() or "(no campaign)"] += 1
        agent = parse_agent(row["Agent"])
        owner_id = owner_ids.get(agent[0]) if agent else None
        report.jaldi_owner[str(owner_id) if owner_id else "unassigned"] += 1
        if jaldi_id in imported:
            report.counts["skipped: already imported"] += 1
            continue
        if status_name.lower() not in statuses:
            raise SystemExit(f"Unknown Jaldi status '{status_name}' (lead {jaldi_id}).")
        status_id, status_ref = statuses[status_name.lower()]
        created = parse_jaldi_time(row["Date Created"])
        updated = parse_jaldi_time(row["Last Updated"]) or created
        notes = parse_jaldi_notes(row["Notes"])
        extracted = aliases.extract(notes.answers)
        cols = extracted.columns
        phone = normalise_phone(
            row["Phone Number"].strip() or str(cols.get("phone_raw") or "") or None
        )
        whatsapp = (
            normalise_phone(str(cols["whatsapp_e164"])) if cols.get("whatsapp_e164") else None
        )
        email = (row["Email"].strip() or str(cols.get("email") or "")).lower() or None
        email = email if email and EMAIL_SHAPE.match(email) else None
        if phone is None and email is None:
            report.counts["failed: no phone or email"] += 1
            continue
        report.counts["phone not valid (kept as typed)"] += 1 if phone and not phone.e164 else 0
        first = row["First Name"].strip() or str(cols.get("full_name") or "").strip() or "Unknown"
        last = row["Last Name"].strip() or None
        campaign_name = row["Campaign"].strip()
        source = lead_source(campaign_name, notes, row["Notes"])
        report.sources[source] += 1
        calls = int(row["Calls Made"] or 0)
        next_due = parse_jaldi_time(row["Next Task Due"])
        last_note = row["Last activity"].strip() or None
        label_ids = []
        for name in parse_labels(row["Labels"]):
            if name.lower() in labels:
                label_ids.append(labels[name.lower()])
            else:
                report.unknown_labels[name] += 1
        for column in ("city", "country_of_interest", "budget_text", "education_level",
                       "english_test_status", "age_text", "has_family", "whatsapp_e164"):  # fmt: skip
            report.filled[column] += 1 if cols.get(column) not in (None, "") else 0
        data = {
            "jaldi_id": jaldi_id, "agent": agent, "owner_id": owner_id, "status_id": status_id,
            "status_ref": status_ref, "created": created, "updated": updated, "notes": notes,
            "answers": extracted.answers, "cols": cols, "phone": phone, "whatsapp": whatsapp,
            "email": email, "first": first[:100], "last": last[:100] if last else None,
            "campaign_id": campaign_ids.get(campaign_name), "campaign": campaign_name or None,
            "source": source, "calls": calls, "next_due": next_due, "last_note": last_note,
            "label_ids": label_ids,
        }  # fmt: skip

        key = person_key(phone.e164 if phone else None, email, phone.raw if phone else None)
        person = people.get(key)
        if person is None and email and phone and phone.e164:
            person = people.get(person_key(None, email, None))
        if person is None:
            person = Person(uuid7(created), True, f"{first} {last or ''}".strip()[:200],
                            phone.e164 if phone else None, email, cols.get("city"), created)  # fmt: skip
            contact_rows.append(person)
        people.setdefault(key, person)
        if email:
            people.setdefault(person_key(None, email, None), person)

        # The same enquiry already arrived live in TEG CRM: update that lead instead.
        same = next(
            (lead for lead in crm_leads.get(person.contact_id, [])
             if abs(lead["at"] - created) < SAME_ENQUIRY_WINDOW and not lead.get("merged")),
            None,
        )  # fmt: skip
        if same is not None:
            same["merged"] = True
            merges.append((same["id"], data))
            continue
        pending.append((data, person))

    # Repeat enquiries: the earliest lead per person is the original, later ones are duplicates.
    for data, person in pending:
        data["lead_id"] = uuid7(data["created"])
        person.leads.append((data["created"], data["lead_id"]))
    persons = {id(p): p for _, p in pending}
    original = {pid: min(p.leads)[1] for pid, p in persons.items()}

    now = datetime.now(UTC)
    import_id = uuid7(now)
    for data, person in pending:
        lead_id = data["lead_id"]
        first_lead = original[id(person)]
        is_dup = first_lead != lead_id
        report.counts["repeat enquiries linked to one person"] += 1 if is_dup else 0
        cols, notes, phone = data["cols"], data["notes"], data["phone"]
        contacted = data["calls"] > 0 or data["status_ref"] not in CONTACTED_STATUSES_EXCLUDED
        src = notes.ad_source
        lead_rows.append((
            lead_id, org_id, person.contact_id, data["campaign_id"], data["owner_id"], data["status_id"],
            data["first"], data["last"], phone.raw if phone else None, phone.e164 if phone else None,
            phone.country_code if phone else None,
            (data["whatsapp"].e164 or data["whatsapp"].raw) if data["whatsapp"] else None,
            data["email"], cols.get("city"), cols.get("country_of_interest"), cols.get("budget_text"),
            cols.get("education_level"), cols.get("english_test_status"), cols.get("age_text"),
            cols.get("has_family"), json.dumps(data["answers"]), notes.rest, data["source"],
            src.get("campaign_name"), src.get("adset_name"), src.get("ad_name"), src.get("form_name"),
            notes.created_at or data["created"], is_dup, first_lead if is_dup else None, data["calls"],
            1 if data["owner_id"] else 0, data["updated"] if contacted else None,
            data["created"] if data["owner_id"] else None, data["updated"] if data["last_note"] else None,
            data["last_note"], data["next_due"], data["jaldi_id"], data["created"], data["updated"],
        ))  # fmt: skip
        add_history(
            data, lead_id, org_id, import_id, label_rows, task_rows, activity_rows, assignment_rows
        )
        report.counts["leads created"] += 1

    if contact_rows:
        await copy_rows(
            conn,
            "contacts",
            records=[
                (
                    p.contact_id,
                    org_id,
                    p.full_name or "Unknown",
                    p.phone_e164,
                    p.email,
                    p.city,
                    p.created_at,
                    p.created_at,
                )
                for p in contact_rows
            ],  # fmt: skip
            columns=[
                "id",
                "organization_id",
                "full_name",
                "phone_e164",
                "email",
                "city",
                "created_at",
                "updated_at",
            ],
        )
    report.counts["contacts created"] = len(contact_rows)
    # Oldest first, so every repeat enquiry's original exists before it (duplicate_of FK).
    lead_rows.sort(key=lambda r: (r[-2], r[0]))
    if lead_rows:
        await copy_rows(
            conn,
            "leads",
            records=lead_rows,
            columns=[
                "id",
                "organization_id",
                "contact_id",
                "campaign_id",
                "owner_user_id",
                "status_id",
                "first_name",
                "last_name",
                "phone_raw",
                "phone_e164",
                "phone_country_code",
                "whatsapp_e164",
                "email",
                "city",
                "country_of_interest",
                "budget_text",
                "education_level",
                "english_test_status",
                "age_text",
                "has_family",
                "form_answers",
                "notes",
                "source",
                "source_campaign_name",
                "source_adset_name",
                "source_ad_name",
                "source_form_name",
                "source_created_at",
                "is_duplicate",
                "duplicate_of_lead_id",
                "calls_made",
                "times_assigned",
                "first_contacted_at",
                "last_assigned_at",
                "last_activity_at",
                "last_activity_note",
                "next_task_due_at",
                "legacy_jaldi_id",
                "created_at",
                "updated_at",
            ],  # fmt: skip
        )

    # Same enquiry already live in TEG CRM: Jaldi's work (status, owner, calls, labels) wins.
    for lead_id, data in merges:
        contacted = data["calls"] > 0 or data["status_ref"] not in CONTACTED_STATUSES_EXCLUDED
        await conn.execute(
            """UPDATE leads SET legacy_jaldi_id=$2, status_id=$3, owner_user_id=coalesce($4, owner_user_id),
                   calls_made=greatest(calls_made, $5), first_contacted_at=coalesce(first_contacted_at, $6),
                   last_activity_note=coalesce($7, last_activity_note), last_activity_at=coalesce($8, last_activity_at),
                   next_task_due_at=coalesce($9, next_task_due_at)
               WHERE id=$1""",
            lead_id, data["jaldi_id"], data["status_id"], data["owner_id"], data["calls"],
            data["updated"] if contacted else None, data["last_note"],
            data["updated"] if data["last_note"] else None, data["next_due"],
        )  # fmt: skip
        add_history(data, lead_id, org_id, import_id, label_rows, task_rows, activity_rows, assignment_rows,
                    merged=True)  # fmt: skip
        report.counts["merged into a lead already in TEG CRM"] += 1

    if label_rows:
        await conn.executemany(
            "INSERT INTO lead_labels (lead_id, label_id, created_at, updated_at) VALUES ($1,$2,$3,$3) "
            "ON CONFLICT DO NOTHING",
            label_rows,
        )
    report.counts["labels attached"] = len(label_rows)
    if task_rows:
        await copy_rows(
            conn,
            "tasks",
            records=task_rows,
            columns=[
                "id",
                "organization_id",
                "lead_id",
                "assigned_to_user_id",
                "type",
                "notes",
                "due_at",
                "created_at",
                "updated_at",
            ],  # fmt: skip
        )
    report.counts["open tasks created"] = len(task_rows)
    if activity_rows:
        await copy_rows(
            conn,
            "activities",
            records=activity_rows,
            columns=[
                "organization_id",
                "lead_id",
                "user_id",
                "type",
                "notes",
                "meta",
                "occurred_at",
                "created_at",
                "updated_at",
            ],  # fmt: skip
        )
    report.counts["timeline entries"] = len(activity_rows)
    if assignment_rows:
        await copy_rows(
            conn,
            "lead_assignments",
            records=assignment_rows,
            columns=["lead_id", "to_user_id", "reason", "created_at", "updated_at"],
        )
    admin = await conn.fetchval("SELECT id FROM users WHERE username='basit'")
    await conn.execute(
        """INSERT INTO imports (id, organization_id, file_name, column_mapping, status, total_rows, imported_rows,
               skipped_duplicate_rows, failed_rows, created_by_user_id, completed_at)
           VALUES ($1,$2,$3,'{"kind":"jaldi_migration"}','completed',$4,$5,$6,$7,$8,now())""",
        import_id, org_id, file_name, len(rows),
        report.counts["leads created"] + report.counts["merged into a lead already in TEG CRM"],
        report.counts["skipped: already imported"], report.counts["failed: no phone or email"], admin,
    )  # fmt: skip
    return report


def add_history(
    data: dict, lead_id: uuid.UUID, org_id: uuid.UUID, import_id: uuid.UUID,
    label_rows: list, task_rows: list, activity_rows: list, assignment_rows: list,
    *, merged: bool = False,
) -> None:  # fmt: skip
    """Labels, the open task, the 'imported' and last-activity timeline entries, the assignment."""
    created, updated, owner = data["created"], data["updated"], data["owner_id"]
    for label_id in data["label_ids"]:
        label_rows.append((lead_id, label_id, created))
    if data["next_due"]:
        task_rows.append((uuid7(created), org_id, lead_id, owner, "call_back", "Follow-up from Jaldi",
                          data["next_due"], updated, updated))  # fmt: skip
    meta = {"imported_from": "jaldi", "jaldi_lead_id": data["jaldi_id"], "import_id": str(import_id),
            "campaign": data["campaign"], "source": data["source"], "channel": "import"}  # fmt: skip
    if data["agent"] and data["agent"][0] == 2052:
        meta["jaldi_agent"] = data["agent"][1]  # Raza Shahid's leads now belong to Abdul Basit
    if merged:
        meta["merged_into_live_lead"] = True
    activity_rows.append(
        (org_id, lead_id, None, "imported", None, json.dumps(meta), created, created, created)
    )
    if owner and not merged:
        activity_rows.append((org_id, lead_id, None, "assigned", None,
                              json.dumps({"from": None, "to": str(owner), "reason": "import"}),
                              created, created, created))  # fmt: skip
        assignment_rows.append((lead_id, owner, "import", created, created))
    if data["last_note"]:
        activity_rows.append((org_id, lead_id, owner, "comment", data["last_note"],
                              json.dumps({"imported_from": "jaldi", "jaldi_field": "Last activity"}),
                              updated, updated, updated))  # fmt: skip


async def reconcile(conn: asyncpg.Connection, report: Report) -> dict[str, collections.Counter]:
    """What TEG CRM now holds for the Jaldi leads (by status, campaign, owner)."""
    result = {}
    for name, sql in {
        "status": """SELECT s.name, count(*) FROM leads l JOIN lead_statuses s ON s.id=l.status_id
                     WHERE l.legacy_jaldi_id IS NOT NULL AND l.deleted_at IS NULL GROUP BY 1""",
        "campaign": """SELECT coalesce(c.legacy_jaldi_name, c.name, '(no campaign)'), count(*) FROM leads l
                       LEFT JOIN campaigns c ON c.id=l.campaign_id
                       WHERE l.legacy_jaldi_id IS NOT NULL AND l.deleted_at IS NULL GROUP BY 1""",
        "owner": """SELECT coalesce(l.owner_user_id::text, 'unassigned'), count(*) FROM leads l
                    WHERE l.legacy_jaldi_id IS NOT NULL AND l.deleted_at IS NULL GROUP BY 1""",
    }.items():
        result[name] = collections.Counter(dict(await conn.fetch(sql)))
    result["users"] = {
        str(r["id"]): r["full_name"] for r in await conn.fetch("SELECT id, full_name FROM users")
    }
    return result


def render(report: Report, rec: dict, file_name: str, applied: bool) -> str:
    """The Markdown report: result counts, reconciliation tables, campaigns."""
    users = rec.pop("users")
    out = [f"# Jaldi migration {'(applied)' if applied else '(dry run, rolled back)'}", "",
           f"File: `{file_name}` · run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC", "", "## Result", ""]  # fmt: skip
    out += [f"- {k}: **{v:,}**" for k, v in report.counts.items() if v]
    out += ["", "## Reconciliation (Jaldi export vs TEG CRM)", ""]
    unexplained = 0
    for title, jaldi, crm, label in (
        ("Status", report.jaldi_status, rec["status"], lambda k: k),
        ("Campaign", report.jaldi_campaign, rec["campaign"], lambda k: k.replace("|", r"\|")),
        ("Owner", report.jaldi_owner, rec["owner"], lambda k: users.get(k, k)),
    ):
        out += [
            f"### By {title.lower()}",
            "",
            f"| {title} | Jaldi | TEG CRM | Difference |",
            "|---|---:|---:|---:|",
        ]
        for key in sorted(set(jaldi) | set(crm), key=lambda k: -jaldi.get(k, 0)):
            diff = crm.get(key, 0) - jaldi.get(key, 0)
            unexplained += abs(diff)
            out.append(f"| {label(key)} | {jaldi.get(key, 0):,} | {crm.get(key, 0):,} | {diff:+,} |" if diff
                       else f"| {label(key)} | {jaldi.get(key, 0):,} | {crm.get(key, 0):,} | |")  # fmt: skip
        out.append("")
    out += [f"**Differences:** {unexplained:,} (each lead counts once per table)", ""]
    out += ["## Lead sources (inferred)", ""] + [
        f"- {k}: {v:,}" for k, v in report.sources.most_common()
    ]
    out += ["", "## Form answers copied into lead fields", ""]
    out += [f"- {k}: {v:,}" for k, v in report.filled.most_common()]
    if report.campaigns_joined:
        out += ["", "## Jaldi campaigns joined to campaigns already in TEG CRM", ""]
        out += [f"- {a} → {b}" for a, b in report.campaigns_joined]
    out += ["", f"## Campaigns created ({len(report.campaigns_created)}, all Active)", "",
            "| Campaign | Type | Programme | Market |", "|---|---|---|---|"]  # fmt: skip
    out += [
        f"| {n.replace('|', chr(92) + '|')} | {t} | {p or '—'} | {m or '—'} |"
        for n, t, p, m in report.campaigns_created
    ]
    if report.unknown_labels:
        out += ["", "## Labels not found in TEG CRM (not attached)", ""]
        out += [f"- {k}: {v}" for k, v in report.unknown_labels.items()]
    return "\n".join(out)


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("csv", type=Path)
    parser.add_argument(
        "--apply", action="store_true", help="write (default: dry run, rolled back)"
    )
    parser.add_argument("--report", type=Path, help="also save the report (Markdown, no PII)")
    args = parser.parse_args()
    asyncio.run(run(args.csv, args.apply, args.report))


if __name__ == "__main__":
    main()
