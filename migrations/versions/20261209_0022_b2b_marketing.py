"""Marketing material for partners.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-09

SQL lives in ``migrations/sql/0022_b2b_marketing.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add marketing tables, partner terms columns and the menu."""
    run_sql_file("0022_b2b_marketing.sql")


def downgrade() -> None:
    """Drop the marketing tables, columns and menu."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'b2b.marketing'")
    op.execute("DELETE FROM app_menus WHERE key = 'b2b.marketing'")
    op.execute(
        "ALTER TABLE partners DROP COLUMN marketing_terms_accepted_by, "
        "DROP COLUMN marketing_terms_accepted_at"
    )
    op.execute("DROP TABLE marketing_downloads")
    op.execute("DROP TABLE marketing_materials")
