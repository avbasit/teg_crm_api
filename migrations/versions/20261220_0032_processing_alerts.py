"""Processing P4: stage clock, processing alerts, authority queries, alert delivery, menus.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-20

SQL lives in ``migrations/sql/0032_processing_alerts.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the stage clock, processing alerts, RFEs, push subscriptions and the menus."""
    run_sql_file("0032_processing_alerts.sql")


def downgrade() -> None:
    """Remove P4 (processing alerts are deleted)."""
    op.execute(
        "DELETE FROM role_menu_permissions"
        " WHERE menu_key IN ('processing.at_risk', 'settings.processing_alerts')"
    )
    op.execute(
        "DELETE FROM app_menus WHERE key IN ('processing.at_risk', 'settings.processing_alerts')"
    )
    op.execute("UPDATE app_menus SET label = 'My Tasks' WHERE key = 'tasks'")
    op.execute("DROP TABLE push_subscriptions")
    op.execute("ALTER TABLE users DROP COLUMN alert_email")
    op.execute("DROP TABLE authority_queries")
    op.execute("DELETE FROM alerts WHERE source = 'processing'")
    op.execute("DROP INDEX ix_alerts_recipient_open")
    op.execute("DROP INDEX uq_alerts_key")
    op.execute("ALTER TABLE alerts DROP COLUMN body, DROP COLUMN alert_key")
    op.execute("ALTER TABLE processing_files DROP COLUMN paused_at, DROP COLUMN paused_seconds")
    op.execute(
        "ALTER TABLE stage_template_stages DROP CONSTRAINT ck_stage_template_stages_expected_unit,"
        " DROP COLUMN expected_unit"
    )
