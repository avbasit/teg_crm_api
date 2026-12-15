"""Processing P0: office time zones, processing roles, one alert engine, programme details.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-15

SQL lives in ``migrations/sql/0028_processing_foundations.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = "('head_of_processing', 'finance', 'compliance_officer', 'case_manager', 'case_assistant')"


def upgrade() -> None:
    """Add office time zones, processing roles, the alerts table and programme details."""
    run_sql_file("0028_processing_foundations.sql")


def downgrade() -> None:
    """Undo P0 (alerts that are not Business Formation ones are deleted)."""
    op.execute("DROP TABLE program_routes")
    op.execute(
        "ALTER TABLE programs DROP COLUMN category, DROP COLUMN agent_of_record_required, "
        "DROP COLUMN min_passport_validity_months"
    )
    op.execute("DELETE FROM alerts WHERE source <> 'business_formation'")
    op.execute("DROP INDEX ix_alerts_subject")
    op.execute(
        "ALTER TABLE alerts DROP CONSTRAINT ck_alerts_business_formation_event, "
        "DROP CONSTRAINT ck_alerts_level, DROP CONSTRAINT ck_alerts_source, "
        "ALTER COLUMN event_id SET NOT NULL, DROP COLUMN snooze_reason, "
        "DROP COLUMN escalation_step, DROP COLUMN link, DROP COLUMN title, DROP COLUMN level, "
        "DROP COLUMN subject_id, DROP COLUMN subject_type, DROP COLUMN source"
    )
    for old, new in (
        ("alerts_pkey", "compliance_reminders_pkey"),
        ("uq_alerts_event_id_phase", "uq_compliance_reminders_event_id_phase"),
        ("alerts_organization_id_fkey", "compliance_reminders_organization_id_fkey"),
        ("alerts_event_id_fkey", "compliance_reminders_event_id_fkey"),
        ("alerts_recipient_user_id_fkey", "compliance_reminders_recipient_user_id_fkey"),
        ("alerts_task_id_fkey", "compliance_reminders_task_id_fkey"),
    ):
        op.execute(f"ALTER TABLE alerts RENAME CONSTRAINT {old} TO {new}")
    op.execute("ALTER INDEX ix_alerts_due RENAME TO ix_compliance_reminders_due")
    op.execute("ALTER INDEX ix_alerts_open RENAME TO ix_compliance_reminders_open")
    op.execute(
        "ALTER TRIGGER trg_alerts_set_updated_at ON alerts "
        "RENAME TO trg_compliance_reminders_set_updated_at"
    )
    op.execute("ALTER TABLE alerts RENAME TO compliance_reminders")
    op.execute(
        "DELETE FROM role_menu_permissions WHERE role_id IN "
        f"(SELECT id FROM roles WHERE key IN {ROLES})"
    )
    op.execute(f"DELETE FROM roles WHERE key IN {ROLES}")
    op.execute(
        "DELETE FROM staff_locations WHERE letter IN ('M', 'U') AND name IN ('Mississauga', 'UK')"
    )
    op.execute("ALTER TABLE staff_locations DROP COLUMN timezone")
