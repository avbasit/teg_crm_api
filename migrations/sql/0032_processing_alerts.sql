-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P4 (revision 0032), 20 Dec 2026.
-- * Stage clock: expected time in calendar days or weeks (decided 20 Dec: calendar time,
--   no holiday calendars). The clock pauses while a file is On hold (client).
-- * Processing alerts on the shared alerts table: stage overrun, required documents
--   missing, documents expiring, authority queries (RFEs), no activity. Each alert has a
--   key so it is raised once; thresholds live in organization settings (Alert Rules).
-- * Authority queries (RFEs) on a file, with a response deadline.
-- * Alerts by email (per user) and to phones (web push subscriptions).
-- * Menus: Processing > At risk; Settings > Alert Rules; My Tasks becomes My Tasks & Alerts.
-- =============================================================================

-- Stage clock -------------------------------------------------------------------------------
ALTER TABLE stage_template_stages
  ADD COLUMN expected_unit text NOT NULL DEFAULT 'days',
  ADD CONSTRAINT ck_stage_template_stages_expected_unit CHECK (expected_unit IN ('days', 'weeks'));
COMMENT ON COLUMN stage_template_stages.expected_unit IS
  'How the expected time was entered (expected_days always holds calendar days; weeks x 7).';

ALTER TABLE processing_files
  ADD COLUMN paused_at timestamptz,
  ADD COLUMN paused_seconds bigint NOT NULL DEFAULT 0;
COMMENT ON COLUMN processing_files.paused_at IS
  'Set while the file is On hold (client): the stage clock is paused from then.';
COMMENT ON COLUMN processing_files.paused_seconds IS
  'Time the stage clock has been paused in the current stage (reset on every stage move).';
UPDATE processing_files SET paused_at = updated_at WHERE status = 'on_hold_client';

-- Alerts --------------------------------------------------------------------------------------
ALTER TABLE alerts
  ADD COLUMN body text,
  ADD COLUMN alert_key text;
COMMENT ON COLUMN alerts.alert_key IS
  'Processing alerts: what the alert is about and at which threshold, so it is raised once '
  '(e.g. sla:<file>:<stage entered>:red:<recipient>).';
CREATE UNIQUE INDEX uq_alerts_key ON alerts (organization_id, alert_key) WHERE alert_key IS NOT NULL;
CREATE INDEX ix_alerts_recipient_open ON alerts (recipient_user_id, released_at)
  WHERE source = 'processing' AND acknowledged_at IS NULL AND cancelled_at IS NULL;

-- Authority queries (RFEs) --------------------------------------------------------------------
CREATE TABLE authority_queries (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id            uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  received_on        date NOT NULL,
  description        text NOT NULL,
  response_due_on    date,
  responded_on       date,
  outcome            text,
  created_by_user_id uuid REFERENCES users (id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  deleted_at         timestamptz,
  CONSTRAINT ck_authority_queries_description CHECK (length(btrim(description)) > 0)
);
COMMENT ON TABLE authority_queries IS
  'Requests for evidence and other queries from a government authority, with a response deadline.';
CREATE INDEX ix_authority_queries_file ON authority_queries (file_id) WHERE deleted_at IS NULL;
CREATE TRIGGER trg_authority_queries_set_updated_at BEFORE UPDATE ON authority_queries
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Alert delivery ------------------------------------------------------------------------------
ALTER TABLE users ADD COLUMN alert_email boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN users.alert_email IS 'Also send processing alerts to the user''s email.';

CREATE TABLE push_subscriptions (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  user_id      uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  endpoint     text NOT NULL,
  p256dh       text NOT NULL,
  auth         text NOT NULL,
  user_agent   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_sent_at timestamptz,
  CONSTRAINT uq_push_subscriptions_endpoint UNIQUE (endpoint)
);
COMMENT ON TABLE push_subscriptions IS
  'Browsers and phones a user allowed to receive alerts on (web push). Removed when the push '
  'service says the subscription is gone.';
CREATE INDEX ix_push_subscriptions_user ON push_subscriptions (user_id);

-- Menus ---------------------------------------------------------------------------------------
UPDATE app_menus SET label = 'My Tasks & Alerts' WHERE key = 'tasks';

INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.at_risk', 'processing', 'At Risk', '/processing/at-risk', 'alert-triangle', 40, true),
  ('settings.processing_alerts', 'settings', 'Alert Rules', '/settings/processing-alerts',
   'bell-ring', 82, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('processing.at_risk'), ('settings.processing_alerts')) AS m(key)
ON CONFLICT DO NOTHING;

-- At Risk: Head of Processing and up (every file). Alert Rules: the Super Admin edits,
-- Administrator and Head of Processing look.
WITH matrix (role_key, menu_key, rights) AS (VALUES
  ('super_admin',        'processing.at_risk',         'V'),
  ('administrator',      'processing.at_risk',         'V'),
  ('head_of_processing', 'processing.at_risk',         'V'),
  ('super_admin',        'settings.processing_alerts', 'VCED'),
  ('administrator',      'settings.processing_alerts', 'V'),
  ('head_of_processing', 'settings.processing_alerts', 'V')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    data_scope = 'all'
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
