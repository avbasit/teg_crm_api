"""No consent form in the CRM: consent is part of the agreement the client signs.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-22

SQL lives in ``migrations/sql/0040_drop_consent.sql``.
"""

from collections.abc import Sequence

from alembic import op

from migrations.sql_runner import run_sql_file

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the consent form versions, the contact consent fields and the menu."""
    run_sql_file("0040_drop_consent.sql")


def downgrade() -> None:
    """Put the empty structures back (the dropped data isn't restored)."""
    op.execute(
        "CREATE TABLE consent_forms ("
        " id uuid PRIMARY KEY DEFAULT uuidv7(),"
        " organization_id uuid NOT NULL REFERENCES organizations (id),"
        " version smallint NOT NULL, title text NOT NULL, body text NOT NULL,"
        " published_at timestamptz, published_by_user_id uuid REFERENCES users (id),"
        " created_by_user_id uuid REFERENCES users (id),"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now(),"
        " CONSTRAINT uq_consent_forms_version UNIQUE (organization_id, version),"
        " CONSTRAINT ck_consent_forms_version CHECK (version > 0))"
    )
    op.execute(
        "ALTER TABLE contacts ADD COLUMN consent_on date, ADD COLUMN consent_version smallint,"
        " ADD COLUMN consent_method text, ADD COLUMN consent_notes text,"
        " ADD COLUMN consent_by_user_id uuid REFERENCES users (id),"
        " ADD COLUMN consent_recorded_at timestamptz"
    )
    op.execute(
        "INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available)"
        " VALUES ('settings.consent', 'settings', 'Consent Form', '/settings/consent',"
        " 'file-signature', 85, true)"
    )
