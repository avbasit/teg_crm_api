"""Processing P6 part 1: KYC/AML records, KYC evidence, consent forms and client consent.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-21

SQL lives in ``migrations/sql/0035_kyc_consent.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MENUS = "('processing.kyc', 'settings.consent')"


def upgrade() -> None:
    """Add KYC records and consent."""
    run_sql_file("0035_kyc_consent.sql")


def downgrade() -> None:
    """Remove KYC records and consent (the records are deleted)."""
    op.execute(f"DELETE FROM role_menu_permissions WHERE menu_key IN {MENUS}")
    op.execute(f"DELETE FROM app_menus WHERE key IN {MENUS}")
    op.execute(
        "ALTER TABLE contacts DROP COLUMN consent_on, DROP COLUMN consent_version,"
        " DROP COLUMN consent_method, DROP COLUMN consent_notes,"
        " DROP COLUMN consent_by_user_id, DROP COLUMN consent_recorded_at"
    )
    op.execute("DROP TABLE consent_forms")
    op.execute("DROP TABLE kyc_evidence")
    op.execute("DROP TABLE kyc_records")
