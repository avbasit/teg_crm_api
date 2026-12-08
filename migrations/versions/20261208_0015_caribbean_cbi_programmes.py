"""Caribbean CBI programmes for B2B partners (data only).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0015_caribbean_cbi_programmes.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the five island programmes; stop offering the combined one to partners."""
    run_sql_file("0015_caribbean_cbi_programmes.sql")


def downgrade() -> None:
    """Offer the combined programme again (the added ones stay: leads may use them)."""
    op.execute("UPDATE programs SET offered_to_partners = true WHERE code = 'CARIBBEAN'")
