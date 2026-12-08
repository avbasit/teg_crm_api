"""Commission and Professional/Processing Fee rates per programme and engagement.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0019_rate_components.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the rate component and the fee columns on Annex 1 rows."""
    run_sql_file("0019_rate_components.sql")


def downgrade() -> None:
    """Drop fee rates and columns (commissions stay)."""
    op.execute("DELETE FROM commission_rates WHERE component = 'professional_fee'")
    op.execute(
        "ALTER TABLE agreement_commissions DROP COLUMN IF EXISTS fee_notes, "
        "DROP COLUMN IF EXISTS fee_currency, DROP COLUMN IF EXISTS fee_rate_value, "
        "DROP COLUMN IF EXISTS fee_rate_type"
    )
    op.execute("DROP INDEX IF EXISTS uq_commission_rates_standard")
    op.execute("DROP INDEX IF EXISTS uq_commission_rates_partner")
    op.execute("ALTER TABLE commission_rates DROP COLUMN IF EXISTS component")
    op.execute(
        "CREATE UNIQUE INDEX uq_commission_rates_standard ON commission_rates "
        "(organization_id, program_id, engagement_type) WHERE partner_id IS NULL AND is_active"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_commission_rates_partner ON commission_rates "
        "(partner_id, program_id, engagement_type) WHERE partner_id IS NOT NULL AND is_active"
    )
