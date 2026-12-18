"""Processing P1: stage lists per programme, processing files, applicants, timeline.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-18

SQL lives in ``migrations/sql/0029_processing_files.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MENUS = "('processing.my_files', 'processing.files', 'settings.processing_stages', 'processing')"


def upgrade() -> None:
    """Add stage lists, processing files and the Processing menus."""
    run_sql_file("0029_processing_files.sql")


def downgrade() -> None:
    """Remove P1 (every processing file is deleted)."""
    op.execute(f"DELETE FROM role_menu_permissions WHERE menu_key IN {MENUS}")
    op.execute(
        "DELETE FROM app_menus WHERE key IN "
        "('processing.my_files', 'processing.files', 'settings.processing_stages')"
    )
    op.execute("DELETE FROM app_menus WHERE key = 'processing'")
    for table in (
        "file_activities",
        "authority_references",
        "stage_history",
        "applicants",
        "processing_file_staff",
        "processing_files",
        "processing_file_counters",
        "stage_template_stages",
        "stage_templates",
    ):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION keep_processing_file_number()")
