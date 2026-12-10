"""Partner referral codes and bank details.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-10

SQL lives in ``migrations/sql/0023_b2b_referral_bank.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add referral codes, bank details and the registration channel."""
    run_sql_file("0023_b2b_referral_bank.sql")


def downgrade() -> None:
    """Drop the referral, bank and registration-channel columns."""
    op.execute("ALTER TABLE partner_client_registrations DROP COLUMN via")
    op.execute("ALTER TABLE leads DROP COLUMN referral_code")
    op.execute("DROP INDEX uq_partners_referral_code")
    op.execute(
        "ALTER TABLE partners DROP COLUMN referral_code, DROP COLUMN bank_details, "
        "DROP COLUMN bank_details_at, DROP COLUMN bank_details_by_partner_user_id, "
        "DROP COLUMN bank_details_by_user_id"
    )
