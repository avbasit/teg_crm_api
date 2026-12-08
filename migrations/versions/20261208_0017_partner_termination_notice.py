"""Ending a partnership with 30 days' notice.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0017_partner_termination_notice.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the notice columns and the 'terminated' agreement status."""
    run_sql_file("0017_partner_termination_notice.sql")


def downgrade() -> None:
    """Drop the notice columns (agreement statuses keep 'terminated' allowed)."""
    op.execute(
        "ALTER TABLE partners DROP COLUMN IF EXISTS termination_clients, "
        "DROP COLUMN IF EXISTS terminated_by_user_id, "
        "DROP COLUMN IF EXISTS termination_effective_at, "
        "DROP COLUMN IF EXISTS termination_notice_at"
    )
