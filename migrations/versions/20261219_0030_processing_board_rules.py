"""Processing P2: stage rules, file tasks, hand-over time, file import, Pipeline menu.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-19

SQL lives in ``migrations/sql/0030_processing_board_rules.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add stage rules, file tasks, hand-over time and the Pipeline menu."""
    run_sql_file("0030_processing_board_rules.sql")


def downgrade() -> None:
    """Remove P2 columns (file tasks are deleted; the 'processing' task type stays)."""
    op.execute("DELETE FROM role_menu_permissions WHERE menu_key = 'processing.board'")
    op.execute("DELETE FROM app_menus WHERE key = 'processing.board'")
    op.execute("DELETE FROM tasks WHERE lead_id IS NULL")
    op.execute("DROP INDEX ix_tasks_file")
    op.execute(
        "ALTER TABLE tasks DROP CONSTRAINT ck_tasks_subject, DROP CONSTRAINT ck_tasks_created_from,"
        " DROP COLUMN file_id, DROP COLUMN title, DROP COLUMN created_from"
    )
    op.execute("ALTER TABLE tasks ALTER COLUMN lead_id SET NOT NULL")
    op.execute("DROP INDEX ix_file_activities_notified")
    op.execute("ALTER TABLE file_activities DROP COLUMN notified_user_ids")
    op.execute("DELETE FROM stage_history WHERE kind = 'imported'")
    op.execute("ALTER TABLE stage_history DROP CONSTRAINT ck_stage_history_kind")
    op.execute(
        "ALTER TABLE stage_history ADD CONSTRAINT ck_stage_history_kind"
        " CHECK (kind IN ('opened', 'forward', 'backward', 'override'))"
    )
    op.execute("DROP INDEX uq_processing_files_legacy_ref")
    op.execute(
        "ALTER TABLE processing_files DROP COLUMN stage_due_on, DROP COLUMN deal_won_at,"
        " DROP COLUMN legacy_ref"
    )
    op.execute(
        "ALTER TABLE stage_template_stages"
        " DROP CONSTRAINT ck_stage_template_stages_task_days,"
        " DROP CONSTRAINT ck_stage_template_stages_notify,"
        " DROP COLUMN task_title, DROP COLUMN task_due_days, DROP COLUMN notify"
    )
