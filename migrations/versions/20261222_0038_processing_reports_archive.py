"""Processing P8 part 1: management reports and Archive offline.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-22

SQL lives in ``migrations/sql/0038_processing_reports_archive.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the Reports menu and the archive columns."""
    run_sql_file("0038_processing_reports_archive.sql")


def downgrade() -> None:
    """Remove the Reports menu and the archive columns."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'processing.reports'")
    op.execute("DELETE FROM app_menus WHERE key = 'processing.reports'")
    op.execute(
        "ALTER TABLE processing_files DROP CONSTRAINT ck_processing_files_archived,"
        " DROP COLUMN archived_documents, DROP COLUMN archived_by_user_id,"
        " DROP COLUMN archived_at"
    )
