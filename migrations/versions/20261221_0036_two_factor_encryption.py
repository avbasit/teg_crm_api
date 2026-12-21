"""Processing P6 part 2: two-step sign-in, encrypted passport numbers and dates of birth.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-21

SQL lives in ``migrations/sql/0036_two_factor_encryption.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add two-step sign-in and field encryption."""
    run_sql_file("0036_two_factor_encryption.sql")


def downgrade() -> None:
    """Remove two-step sign-in (encrypted values must be decrypted by the app first)."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'settings.security'")
    op.execute("DELETE FROM app_menus WHERE key = 'settings.security'")
    op.execute(
        "UPDATE organizations SET settings = settings #- '{security,two_factor_required_from}'"
    )
    op.execute("DROP INDEX ix_applicants_passport_hash")
    op.execute(
        "ALTER TABLE applicants DROP COLUMN passport_hash,"
        " ALTER COLUMN date_of_birth TYPE date USING date_of_birth::date"
    )
    op.execute("DROP TABLE user_trusted_devices")
    op.execute(
        "ALTER TABLE users DROP CONSTRAINT ck_users_totp, DROP COLUMN totp_secret,"
        " DROP COLUMN totp_pending_secret, DROP COLUMN totp_enabled_at,"
        " DROP COLUMN totp_last_step, DROP COLUMN recovery_code_hashes"
    )
