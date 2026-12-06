"""Business Formation phase 1: programme flag, leads.program_id, company records, menu.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-06

SQL lives in ``migrations/sql/0009_business_formation_records.sql`` (also used by the
throwaway end-to-end test database).
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the company records and the Business Formation menu."""
    run_sql_file("0009_business_formation_records.sql")


def downgrade() -> None:
    """Remove them again."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'business_formation'")
    op.execute("DELETE FROM app_menus WHERE key = 'business_formation'")
    op.execute("DROP TABLE IF EXISTS business_entities")
    op.execute("ALTER TABLE leads DROP COLUMN IF EXISTS program_id")
    op.execute("ALTER TABLE programs DROP COLUMN IF EXISTS is_business_formation")
