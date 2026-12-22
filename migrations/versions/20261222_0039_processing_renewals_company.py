"""Processing P8 part 2a: renewals and the Business Formation link.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-22

SQL lives in ``migrations/sql/0039_processing_renewals_company.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add valid-until dates, renewal and company links, and the Renewals menu."""
    run_sql_file("0039_processing_renewals_company.sql")


def downgrade() -> None:
    """Remove them."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'processing.renewals'")
    op.execute("DELETE FROM app_menus WHERE key = 'processing.renewals'")
    op.execute("ALTER TABLE programs DROP COLUMN needs_company")
    op.execute(
        "ALTER TABLE processing_files DROP COLUMN business_entity_id,"
        " DROP COLUMN renewal_of_file_id"
    )
    op.execute("ALTER TABLE applicants DROP COLUMN valid_until")
