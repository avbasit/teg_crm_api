"""Staff codes (S + location letter + number from 1001) and staff locations.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-13

SQL lives in ``migrations/sql/0026_staff_codes.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add staff locations, staff codes and the triggers that give and keep them."""
    run_sql_file("0026_staff_codes.sql")


def downgrade() -> None:
    """Remove staff codes and locations."""
    op.execute("DROP TRIGGER trg_users_keep_staff_code ON users")
    op.execute("DROP TRIGGER trg_users_staff_code ON users")
    op.execute("DROP FUNCTION keep_staff_code()")
    op.execute("DROP FUNCTION assign_staff_code()")
    op.execute("ALTER TABLE users DROP COLUMN staff_code, DROP COLUMN staff_location_id")
    op.execute("DROP SEQUENCE staff_code_seq")
    op.execute("DROP TABLE staff_locations")
