"""Processing P7: the partner's view of their clients' files.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-21

SQL lives in ``migrations/sql/0037_partner_file_view.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record partner uploads on file documents."""
    run_sql_file("0037_partner_file_view.sql")


def downgrade() -> None:
    """Drop the partner upload column."""
    op.execute("DROP INDEX ix_processing_files_partner")
    op.execute(
        "ALTER TABLE file_document_versions DROP CONSTRAINT ck_file_document_versions_uploader,"
        " DROP COLUMN uploaded_by_partner_user_id"
    )
