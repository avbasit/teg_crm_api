"""Phone notifications for new leads, task reminders and other bell notices.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-21

SQL lives in ``migrations/sql/0033_push_notifications.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add per-user muted kinds and the record of what was sent."""
    run_sql_file("0033_push_notifications.sql")


def downgrade() -> None:
    """Remove them."""
    op.execute("DROP TABLE push_sent")
    op.execute("ALTER TABLE users DROP COLUMN push_muted")
