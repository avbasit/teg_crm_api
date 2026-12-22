"""Processing file scope: Partnerships Manager own (+ partner files), Sales Manager subtree.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-22

SQL lives in ``migrations/sql/0042_processing_scope_fix.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Narrow the two roles' processing scopes."""
    run_sql_file("0042_processing_scope_fix.sql")


def downgrade() -> None:
    """Put the earlier scopes back."""
    op.execute(
        "UPDATE role_menu_permissions p SET data_scope = 'all' FROM roles r"
        " WHERE r.id = p.role_id AND r.key = 'partnerships_manager'"
        " AND p.menu_key IN ('processing.files', 'processing.board', 'processing.renewals')"
        " AND p.data_scope = 'own'"
    )
    op.execute(
        "UPDATE role_menu_permissions p SET data_scope = 'team' FROM roles r"
        " WHERE r.id = p.role_id AND r.key = 'sales_manager'"
        " AND p.menu_key LIKE 'processing.%' AND p.data_scope = 'subtree'"
    )
