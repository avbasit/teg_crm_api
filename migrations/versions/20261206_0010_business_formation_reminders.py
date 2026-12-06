"""Business Formation phase 2: compliance cycles and reminders, new task and activity types.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-06

SQL lives in ``migrations/sql/0010_business_formation_reminders.sql`` (also used by the
throwaway end-to-end test database).
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add compliance_events and compliance_reminders, and the enum values they use."""
    run_sql_file("0010_business_formation_reminders.sql")


def downgrade() -> None:
    """Drop the tables (enum values added to task_type / activity_type stay)."""
    op.execute("DROP TABLE IF EXISTS compliance_reminders")
    op.execute("DROP TABLE IF EXISTS compliance_events")
