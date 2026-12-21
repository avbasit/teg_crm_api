"""Processing P5: fee templates, file payments, payment gates, partner commission, rates, sign-off.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-21

SQL lives in ``migrations/sql/0034_processing_money.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MENUS = "('processing.payments', 'settings.fee_templates', 'settings.exchange_rates')"


def upgrade() -> None:
    """Add money on processing files."""
    run_sql_file("0034_processing_money.sql")


def downgrade() -> None:
    """Remove P5 (payments are deleted)."""
    op.execute(f"DELETE FROM role_menu_permissions WHERE menu_key IN {MENUS}")
    op.execute(f"DELETE FROM app_menus WHERE key IN {MENUS}")
    op.execute("DROP TABLE fx_rates")
    op.execute("DROP TABLE file_commissions")
    op.execute(
        "ALTER TABLE processing_files DROP COLUMN payments_folder_id,"
        " DROP COLUMN finance_signed_off_at, DROP COLUMN finance_signed_off_by_user_id"
    )
    op.execute("DROP TABLE file_payments")
    op.execute("DROP TABLE fee_template_items")
