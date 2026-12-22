"""Lead follow-ups on Google Calendar: sync state on tasks.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-22

SQL lives in ``migrations/sql/0041_task_calendar.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the calendar columns to tasks."""
    run_sql_file("0041_task_calendar.sql")


def downgrade() -> None:
    """Drop the calendar columns."""
    op.execute("DROP INDEX IF EXISTS ix_tasks_calendar_sync")
    op.execute(
        "ALTER TABLE tasks DROP COLUMN calendar_event_id, DROP COLUMN calendar_sync_needed,"
        " DROP COLUMN calendar_attempts, DROP COLUMN calendar_error,"
        " DROP COLUMN calendar_synced_at"
    )
