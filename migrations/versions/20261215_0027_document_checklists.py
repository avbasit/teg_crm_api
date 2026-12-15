"""Document checklists as a third kind of partner marketing material.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-15

SQL lives in ``migrations/sql/0027_document_checklists.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow the kind 'document_checklist'."""
    run_sql_file("0027_document_checklists.sql")


def downgrade() -> None:
    """Back to flyers and process flows (checklist rows are withdrawn first)."""
    op.execute(
        "UPDATE marketing_materials SET kind = 'process_flow', status = 'removed' "
        "WHERE kind = 'document_checklist'"
    )
    op.execute("ALTER TABLE marketing_materials DROP CONSTRAINT marketing_materials_kind_check")
    op.execute(
        "ALTER TABLE marketing_materials ADD CONSTRAINT marketing_materials_kind_check "
        "CHECK (kind IN ('flyer', 'process_flow'))"
    )
