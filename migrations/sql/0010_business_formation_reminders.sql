-- =============================================================================
-- TEG CRM - Business Formation, phase 2: reminders (revision 0010)
-- Renewal, CT and VAT cycles with their reminder phases; tasks and timeline types.
-- =============================================================================

ALTER TYPE task_type ADD VALUE IF NOT EXISTS 'renewal';
ALTER TYPE task_type ADD VALUE IF NOT EXISTS 'ct_filing';
ALTER TYPE task_type ADD VALUE IF NOT EXISTS 'vat_filing';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'compliance_done';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'compliance_skipped';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'company_liquidated';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'compliance_reopened';

-- One due date per obligation cycle (renewal and CT yearly, VAT quarterly).
CREATE TABLE compliance_events (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id    uuid NOT NULL REFERENCES organizations(id),
  entity_id          uuid NOT NULL REFERENCES business_entities(id) ON DELETE CASCADE,
  kind               text NOT NULL,
  due_date           date NOT NULL,
  status             text NOT NULL DEFAULT 'open',
  outcome            text,
  skip_reason        text,
  closed_at          timestamptz,
  closed_by_user_id  uuid REFERENCES users(id),
  escalated_at       timestamptz,
  task_id            uuid REFERENCES tasks(id) ON DELETE SET NULL,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_compliance_events_kind CHECK (kind IN ('renewal', 'ct_filing', 'vat_filing')),
  CONSTRAINT ck_compliance_events_status CHECK (status IN ('open', 'done', 'skipped', 'cancelled')),
  CONSTRAINT ck_compliance_events_outcome CHECK (outcome IS NULL OR outcome IN ('renewed', 'filed'))
);
-- At most one open cycle per company and obligation.
CREATE UNIQUE INDEX uq_compliance_events_entity_id_kind_open
  ON compliance_events (entity_id, kind) WHERE status = 'open';
CREATE INDEX ix_compliance_events_organization_id_due_date
  ON compliance_events (organization_id, due_date) WHERE status = 'open';
CREATE TRIGGER trg_compliance_events_set_updated_at
  BEFORE UPDATE ON compliance_events FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE compliance_events IS
  'Business Formation: one renewal / CT filing / VAT filing cycle of a company, open until done, skipped or cancelled.';

-- One pop-up phase per cycle (e.g. 2 months, 15 days before the due date).
CREATE TABLE compliance_reminders (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id    uuid NOT NULL REFERENCES organizations(id),
  event_id           uuid NOT NULL REFERENCES compliance_events(id) ON DELETE CASCADE,
  phase              text NOT NULL,
  fire_on            date NOT NULL,
  recipient_user_id  uuid REFERENCES users(id),
  released_at        timestamptz,
  acknowledged_at    timestamptz,
  snoozed_until      timestamptz,
  cancelled_at       timestamptz,
  task_id            uuid REFERENCES tasks(id) ON DELETE SET NULL,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_compliance_reminders_event_id_phase UNIQUE (event_id, phase)
);
CREATE INDEX ix_compliance_reminders_due
  ON compliance_reminders (fire_on) WHERE released_at IS NULL AND cancelled_at IS NULL;
CREATE INDEX ix_compliance_reminders_open
  ON compliance_reminders (organization_id, released_at)
  WHERE released_at IS NOT NULL AND acknowledged_at IS NULL AND cancelled_at IS NULL;
CREATE TRIGGER trg_compliance_reminders_set_updated_at
  BEFORE UPDATE ON compliance_reminders FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE compliance_reminders IS
  'Business Formation pop-up phases; released by the daily 08:00 Dubai job (or at once for late entries).';
