"""Commission for TEG staff (rates per programme, optional per-person rates).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-12

SQL lives in ``migrations/sql/0025_staff_commission.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the staff commission rates table and the menu."""
    run_sql_file("0025_staff_commission.sql")


def downgrade() -> None:
    """Drop the table and the menu."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'staff_commission'")
    op.execute("DELETE FROM app_menus WHERE key = 'staff_commission'")
    op.execute("DROP TABLE staff_commission_rates")
