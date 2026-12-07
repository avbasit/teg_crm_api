"""B2B Collaborator Portal B1: partners, logins, engagements, agreements, Annex 1, documents.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-07

SQL lives in ``migrations/sql/0012_b2b_onboarding.sql`` (also used by the throwaway
end-to-end test database).
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the partner onboarding tables, role, menus and starting templates."""
    run_sql_file("0012_b2b_onboarding.sql")


def downgrade() -> None:
    """Remove them again."""
    for table in (
        "agreement_commissions",
        "commission_rates",
        "agreement_annexes",
        "partner_agreements",
        "partner_documents",
        "agreement_templates",
        "partner_engagement_programs",
        "partner_engagements",
        "partner_tokens",
        "partner_sessions",
        "partner_users",
        "partners",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    op.execute("DROP SEQUENCE IF EXISTS partner_code_seq")
    op.execute("DROP SEQUENCE IF EXISTS partner_agreement_ref_seq")
    op.execute(
        "DELETE FROM role_menu_permissions WHERE menu_key IN ('b2b.applications', 'b2b.partners', "
        "'settings.b2b_templates', 'settings.b2b_commissions', 'settings.b2b')"
    )
    op.execute(
        "DELETE FROM app_menus WHERE key IN ('b2b.applications', 'b2b.partners', "
        "'settings.b2b_templates', 'settings.b2b_commissions', 'settings.b2b', 'b2b')"
    )
    op.execute(
        "DELETE FROM role_menu_permissions WHERE role_id IN "
        "(SELECT id FROM roles WHERE key = 'partnerships_manager')"
    )
    op.execute("DELETE FROM roles WHERE key = 'partnerships_manager'")
