"""B2B Collaborator Portal B2: partner client registration, claims, partner leads.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0014_b2b_client_registration.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the registrations table, partner columns on leads, and two B2B menus."""
    run_sql_file("0014_b2b_client_registration.sql")


def downgrade() -> None:
    """Remove them (enum values stay: Postgres can't drop them)."""
    op.execute("DROP TABLE IF EXISTS partner_client_registrations")
    op.execute(
        "ALTER TABLE leads DROP COLUMN IF EXISTS partner_registered_at, "
        "DROP COLUMN IF EXISTS partner_engagement_id, DROP COLUMN IF EXISTS partner_id"
    )
    op.execute(
        "DELETE FROM role_menu_permissions WHERE menu_key IN ('b2b.clients', 'b2b.duplicates')"
    )
    op.execute("DELETE FROM app_menus WHERE key IN ('b2b.clients', 'b2b.duplicates')")
