"""Notifications: per-user read state for the bell, plus two indexes.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-06

SQL lives in ``migrations/sql/0008_notifications.sql`` (also used by the
throwaway end-to-end test database).
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add users.notification_state and the bell's indexes."""
    run_sql_file("0008_notifications.sql")


def downgrade() -> None:
    """Remove them again."""
    op.execute("DROP INDEX IF EXISTS ix_leads_organization_id_unassigned_created_at")
    op.execute("DROP INDEX IF EXISTS ix_lead_assignments_to_user_id_created_at")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS notification_state")
