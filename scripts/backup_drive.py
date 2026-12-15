"""Nightly database backup: upload to Google Drive, check a restore, keep 30 days.

Run by ``.github/workflows/backup.yml``. The workflow makes the dump (``pg_dump``) and
encrypts it (``gpg``, AES-256); this script does the parts that need Python:

* ``upload FILE``   puts the encrypted dump in the backup folder (resumable, 8 MB parts).
* ``verify``        compares row counts of every table in the live database with the copy
                    restored on the runner, and checks both are on the same migration.
* ``prune``         moves copies older than ``BACKUP_KEEP_DAYS`` (30) to the Shared Drive's
                    bin, which empties itself after a further 30 days. Never the newest copy.

Actions logs can be read by anyone with access to the repo, so this script prints file names,
sizes and table names only, never data or connection strings.

Environment: GOOGLE_ACCESS_TOKEN (from keyless sign-in; or GOOGLE_SERVICE_ACCOUNT_JSON),
BACKUP_DRIVE_FOLDER_ID, BACKUP_KEEP_DAYS;
for ``verify``, BACKUP_DATABASE_URL (live) and RESTORED_DATABASE_URL (the runner's copy).
Restore steps: ``teg_crm/docs/backups.md``.
"""

import asyncio
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.integrations.drive import DriveApi, GoogleDrive  # noqa: E402

PART = 8 * 1024 * 1024  # a multiple of 256 KiB, as Google's resumable uploads require
NAME = re.compile(r"^teg-crm-(\d{4}-\d{2}-\d{2})_(\d{4})\.dump\.gpg$")


def backup_name(now: datetime) -> str:
    """File name for a backup taken at ``now`` (UTC), e.g. teg-crm-2026-12-13_2300.dump.gpg."""
    return f"teg-crm-{now.astimezone(UTC):%Y-%m-%d_%H%M}.dump.gpg"


def backup_time(name: str) -> datetime | None:
    """When a backup was taken, from its name; None for any other file in the folder."""
    match = NAME.match(name)
    if not match:
        return None
    return datetime.strptime(f"{match[1]} {match[2]}", "%Y-%m-%d %H%M").replace(tzinfo=UTC)


async def upload(drive: DriveApi, path: Path, folder_id: str) -> str:
    """Upload ``path`` into ``folder_id`` in parts; returns the Drive file ID."""
    data = path.read_bytes()
    url = await drive.start_upload(
        path.name, "application/pgp-encrypted", len(data), folder_id, None
    )
    for start in range(0, len(data), PART):
        result = await drive.upload_chunk(url, data[start : start + PART], start, len(data))
        if result.done and result.file_id:
            return result.file_id
    raise RuntimeError("Drive did not confirm the upload.")


async def prune(drive: DriveApi, folder_id: str, now: datetime, keep_days: int) -> list[str]:
    """Trash backups older than ``keep_days``, keeping the newest whatever its age."""
    backups = sorted(
        (taken, file)
        for file in await drive.list_in_folders([folder_id])
        if (taken := backup_time(file.name)) is not None
    )
    cutoff = now - timedelta(days=keep_days)
    trashed: list[str] = []
    for taken, file in backups[:-1]:
        if taken < cutoff:
            await drive.delete(file.id)
            trashed.append(file.name)
    return trashed


def _counts(url: str) -> tuple[dict[str, int], str | None]:
    """Row count of every table in the public schema, and the migration revision."""
    import psycopg  # noqa: PLC0415 - only the verify step needs a database

    with psycopg.connect(url, connect_timeout=30) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
            )
        ]
        counts = {
            table: conn.execute(f'SELECT count(*) FROM public."{table}"').fetchone()[0]  # noqa: S608
            for table in tables
        }
        revision = None
        if "alembic_version" in counts:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            revision = row[0] if row else None
    return counts, revision


def compare(live: dict[str, int], restored: dict[str, int]) -> list[str]:
    """Tables whose restored row count is off by more than writes during the backup explain.

    The live counts are read a few minutes after the dump, so busy tables (job runs, audit
    log, sessions) may have grown a little: allow 20 rows or 1%, whichever is more.
    """
    problems = [f"{t}: missing from the copy" for t in sorted(live.keys() - restored.keys())]
    for table in sorted(live.keys() & restored.keys()):
        allowed = max(20, live[table] // 100)
        if abs(live[table] - restored[table]) > allowed:
            problems.append(f"{table}: live {live[table]}, copy {restored[table]}")
    return problems


def _drive() -> tuple[GoogleDrive, str]:
    folder_id = os.environ["BACKUP_DRIVE_FOLDER_ID"]
    if token := os.environ.get("GOOGLE_ACCESS_TOKEN"):
        return GoogleDrive.with_access_token(token, folder_id), folder_id
    return GoogleDrive(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"], folder_id), folder_id


def main(argv: list[str]) -> int:
    """Command line: upload FILE | verify | prune."""
    command = argv[1] if len(argv) > 1 else ""
    if command == "upload" and len(argv) == 3:  # noqa: PLR2004
        drive, folder_id = _drive()
        path = Path(argv[2])
        asyncio.run(upload(drive, path, folder_id))
        print(f"Uploaded {path.name} ({path.stat().st_size / 1_048_576:.1f} MB).")
        return 0
    if command == "verify":
        live, live_rev = _counts(os.environ["BACKUP_DATABASE_URL"])
        restored, restored_rev = _counts(os.environ["RESTORED_DATABASE_URL"])
        problems = compare(live, restored)
        if live_rev != restored_rev:
            problems.append(f"migration: live {live_rev}, copy {restored_rev}")
        if problems:
            print("The restored copy does not match:", *problems, sep="\n  ")
            return 1
        print(f"Restore check passed: {len(restored)} tables, migration {restored_rev}.")
        return 0
    if command == "prune":
        drive, folder_id = _drive()
        keep = int(os.environ.get("BACKUP_KEEP_DAYS") or 30)
        trashed = asyncio.run(prune(drive, folder_id, datetime.now(UTC), keep))
        print(f"Moved {len(trashed)} backup(s) older than {keep} days to the bin.", *trashed)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
