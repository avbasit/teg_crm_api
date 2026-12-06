"""Rename the "UK Business Formation" programme to "Business Formation".

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06

SQL lives in ``migrations/sql/0011_business_formation_name.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Rename the programme (code BUSINESS_FORMATION, no country)."""
    run_sql_file("0011_business_formation_name.sql")


def downgrade() -> None:
    """Back to the UK name."""
    op.execute(
        "UPDATE programs SET name = 'UK Business Formation', code = 'UK_BUSINESS', "
        "country = 'United Kingdom' WHERE code = 'BUSINESS_FORMATION'"
    )
