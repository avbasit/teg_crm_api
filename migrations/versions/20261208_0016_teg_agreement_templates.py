"""TEG's B2B Collaborator and Submission Agent agreement templates (data only).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-08

SQL lives in ``migrations/sql/0016_teg_agreement_templates.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add TEG's wording as the next version of each template and retire the placeholders."""
    run_sql_file("0016_teg_agreement_templates.sql")


def downgrade() -> None:
    """Make the previous version of each template active again."""
    op.execute(
        "UPDATE agreement_templates t SET is_active = (t.version = sub.prev) "
        "FROM (SELECT organization_id, engagement_type, max(version) - 1 AS prev "
        "FROM agreement_templates GROUP BY organization_id, engagement_type) sub "
        "WHERE sub.organization_id = t.organization_id AND sub.engagement_type = t.engagement_type"
    )
