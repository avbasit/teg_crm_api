"""Client contracts C0: contact address and guardian, Visit Visa, Contracts rights.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-24

SQL lives in ``migrations/sql/0043_contracts_groundwork.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the contract groundwork."""
    run_sql_file("0043_contracts_groundwork.sql")


def downgrade() -> None:
    """Remove the rights and columns; Visit Visa programmes stay unless unused."""
    op.execute(
        "DELETE FROM role_menu_permissions WHERE menu_key IN"
        " ('contracts.all', 'contracts.approve', 'settings.contracts')"
    )
    op.execute(
        "DELETE FROM app_menus WHERE key IN"
        " ('contracts.all', 'contracts.approve', 'settings.contracts')"
    )
    op.execute("DELETE FROM app_menus WHERE key = 'contracts'")
    op.execute("UPDATE programs SET category = 'other' WHERE category = 'visit_visa'")
    op.execute("ALTER TABLE programs DROP CONSTRAINT ck_programs_category")
    op.execute(
        "ALTER TABLE programs ADD CONSTRAINT ck_programs_category CHECK (category IS NULL"
        " OR category IN ('cbi', 'rbi', 'business_visa', 'talent_visa', 'skilled', 'dnv',"
        " 'residency', 'student', 'company', 'other'))"
    )
    op.execute(
        "ALTER TABLE contacts DROP CONSTRAINT ck_contacts_guardian_relationship,"
        " DROP COLUMN address, DROP COLUMN address_country, DROP COLUMN guardian_name,"
        " DROP COLUMN guardian_relationship, DROP COLUMN guardian_email,"
        " DROP COLUMN guardian_phone, DROP COLUMN guardian_id_number"
    )
