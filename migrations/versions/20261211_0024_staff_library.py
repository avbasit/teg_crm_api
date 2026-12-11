"""Marketing material for TEG staff (a Drive-mirrored library).

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-11

SQL lives in ``migrations/sql/0024_staff_library.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the library table and the menu."""
    run_sql_file("0024_staff_library.sql")


def downgrade() -> None:
    """Drop the library table and the menu."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'marketing_material'")
    op.execute("DELETE FROM app_menus WHERE key = 'marketing_material'")
    op.execute("DROP TABLE library_items")
    op.execute("UPDATE app_menus SET label = 'Marketing Material' WHERE key = 'b2b.marketing'")
