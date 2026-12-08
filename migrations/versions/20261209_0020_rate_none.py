"""'No commission' and 'to be agreed' as explicit rate types.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-09

SQL lives in ``migrations/sql/0020_rate_none.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow rate types none and tba."""
    run_sql_file("0020_rate_none.sql")


def downgrade() -> None:
    """Remove none/tba rates and restore the original checks."""
    op.execute("DELETE FROM commission_rates WHERE rate_type IN ('none', 'tba')")
    op.execute("ALTER TABLE commission_rates DROP CONSTRAINT ck_commission_rates_rate_type")
    op.execute(
        "ALTER TABLE commission_rates ADD CONSTRAINT ck_commission_rates_rate_type "
        "CHECK (rate_type IN ('percent', 'fixed'))"
    )
    op.execute(
        "ALTER TABLE commission_rates DROP CONSTRAINT ck_commission_rates_fixed_has_currency"
    )
    op.execute(
        "ALTER TABLE commission_rates ADD CONSTRAINT ck_commission_rates_fixed_has_currency "
        "CHECK (rate_type = 'percent' OR currency IS NOT NULL)"
    )
