"""Programmes offered to B2B partners; 17 new programmes.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0013_b2b_programmes.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add programs.offered_to_partners and the new programmes."""
    run_sql_file("0013_b2b_programmes.sql")


def downgrade() -> None:
    """Drop the flag (the added programmes stay: leads may use them)."""
    op.execute("ALTER TABLE programs DROP COLUMN IF EXISTS offered_to_partners")
