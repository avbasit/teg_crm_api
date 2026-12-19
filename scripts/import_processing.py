"""Import TEG's files in progress from the processing sheet (Processing P2).

Usage (from the repo root; DATABASE_URL from .env or the environment):
    uv run python scripts/import_processing.py "<sheet.xlsx>" --as basit               # dry run
    uv run python scripts/import_processing.py "<sheet.xlsx>" --as basit --apply       # writes
    uv run python scripts/import_processing.py "<sheet.xlsx>" --as basit --report r.md
    uv run python scripts/import_processing.py "<sheet.xlsx>" --as basit --map "Dominica=DM_CBI"

One tab per programme. Everything runs in one transaction: a dry run does the whole import,
prints the reconciliation report, then rolls back. Re-running is safe: files already
imported (same tab and file number) are skipped. The report has no client names, phones or
emails, so it can be shared. Sheet layout and matching rules: app/services/processing_import.py
and the runbook in the web repo, docs/Processing Section/processing-import.md.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
load_dotenv(REPO / ".env")

import openpyxl  # noqa: E402  (dev dependency: only this script reads spreadsheets)
from sqlalchemy import select  # noqa: E402

from app.core.database import get_session_factory  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.services.processing_import import Sheet, import_sheets, parse_sheet  # noqa: E402


def read_workbook(path: Path, only: list[str]) -> list[Sheet]:
    """Every tab (or the ones named) as parsed sheets."""
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets = []
    for worksheet in workbook.worksheets:
        if only and worksheet.title.strip().casefold() not in only:
            continue
        rows = [list(row) for row in worksheet.iter_rows(values_only=True)]
        sheets.append(parse_sheet(worksheet.title, rows))
    return sheets


async def run(args: argparse.Namespace) -> int:
    """Import in one transaction; commit only with ``--apply``."""
    sheets = read_workbook(args.workbook, [t.strip().casefold() for t in args.tab or []])
    if not sheets:
        print("No tabs to import.", file=sys.stderr)
        return 1
    program_map = dict(item.split("=", 1) for item in args.map or [])
    async with get_session_factory()() as session:
        actor = await session.scalar(
            select(User).where(User.username == args.actor, User.archived_at.is_(None))
        )
        if actor is None:
            print(f"No user '{args.actor}'.", file=sys.stderr)
            return 1
        try:
            report = await import_sheets(session, actor, sheets, program_map=program_map)
            if args.apply:
                await session.commit()
            else:
                await session.rollback()
        except Exception:
            await session.rollback()
            raise
    text = report.markdown(applied=args.apply)
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0


def main() -> None:
    """Parse arguments and run."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--as", dest="actor", required=True, help="username recorded as importer")
    parser.add_argument("--apply", action="store_true", help="write (default: dry run)")
    parser.add_argument("--tab", action="append", help="only this tab (repeatable)")
    parser.add_argument(
        "--map", action="append", help='tab to programme, e.g. "Dominica=DM_CBI" (repeatable)'
    )
    parser.add_argument("--report", type=Path, help="also save the report (Markdown, no PII)")
    args = parser.parse_args()
    if any("=" not in item for item in args.map or []):
        parser.error('--map takes "Tab name=PROGRAMME_CODE"')
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
