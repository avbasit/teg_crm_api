"""A second role per user.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-09

SQL lives in ``migrations/sql/0021_second_role.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add users.second_role_id."""
    run_sql_file("0021_second_role.sql")


def downgrade() -> None:
    """Drop users.second_role_id."""
    op.execute("ALTER TABLE users DROP COLUMN second_role_id")
