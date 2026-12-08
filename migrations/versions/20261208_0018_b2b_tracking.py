"""B2B Collaborator Portal B3: milestones, shared updates, document requests.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0018_b2b_tracking.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add milestone columns, the shared flag on activities and document requests."""
    run_sql_file("0018_b2b_tracking.sql")


def downgrade() -> None:
    """Remove them (enum values stay: Postgres can't drop them)."""
    op.execute("DROP TABLE IF EXISTS partner_document_requests")
    op.execute(
        "ALTER TABLE leads DROP COLUMN IF EXISTS partner_notify, "
        "DROP COLUMN IF EXISTS partner_milestone_at, DROP COLUMN IF EXISTS partner_milestone"
    )
    op.execute("ALTER TABLE activities DROP COLUMN IF EXISTS is_shared_with_partner")
