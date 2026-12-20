"""Processing P3: document checklists, file documents and versions, documents stage gate.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-20

SQL lives in ``migrations/sql/0031_processing_documents.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add checklists, file documents, versions and the Document Checklists menu."""
    run_sql_file("0031_processing_documents.sql")


def downgrade() -> None:
    """Remove P3 tables and columns (files in Google Drive are left alone)."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'settings.document_checklists'")
    op.execute("DELETE FROM app_menus WHERE key = 'settings.document_checklists'")
    op.execute("ALTER TABLE stage_template_stages DROP COLUMN documents_verified")
    op.execute("DROP TABLE file_document_versions")
    op.execute("DROP TABLE file_documents")
    op.execute("ALTER TABLE applicants DROP COLUMN drive_folder_id")
    op.execute("ALTER TABLE processing_files DROP COLUMN drive_folder_id")
    op.execute("DROP TABLE document_requirements")
