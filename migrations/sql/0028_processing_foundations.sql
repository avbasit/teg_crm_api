-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P0: foundations (revision 0028), 15 Dec 2026.
-- * Offices: each staff location has a time zone (SLA days will count in the file's
--   office zone); Mississauga (M) and UK (U) are added.
-- * Roles for the processing team, with an Agent's CRM rights to start with (adjust in
--   Roles & Permissions). Processing pages and their rights come with phase P1.
-- * One alert engine: the Business Formation reminder table becomes the general
--   "alerts" table (rows kept as they are), so later modules raise alerts in one place.
-- * Programmes: category, agent of record, minimum passport validity, investment routes.
-- =============================================================================

-- Offices ---------------------------------------------------------------------------------
ALTER TABLE staff_locations ADD COLUMN timezone text NOT NULL DEFAULT 'Asia/Dubai';
UPDATE staff_locations SET timezone = 'Asia/Karachi' WHERE letter = 'L';
COMMENT ON COLUMN staff_locations.timezone IS
  'IANA time zone of the office; processing SLA days are counted in the file office''s zone.';

INSERT INTO staff_locations (organization_id, name, letter, timezone, sort_order)
SELECT o.id, v.name, v.letter, v.timezone,
       COALESCE((SELECT max(sort_order) FROM staff_locations s WHERE s.organization_id = o.id), 0) + v.n
FROM organizations o
CROSS JOIN (VALUES ('Mississauga', 'M', 'America/Toronto', 1),
                   ('UK', 'U', 'Europe/London', 2)) AS v(name, letter, timezone, n)
WHERE NOT EXISTS (
  SELECT 1 FROM staff_locations s
  WHERE s.organization_id = o.id AND (s.letter = v.letter OR s.name = v.name)
);

-- Processing roles --------------------------------------------------------------------------
INSERT INTO roles (organization_id, key, name, description, hierarchy_level, data_scope, is_system)
SELECT o.id, v.key, v.name, v.description, v.level, v.scope::data_scope, true
FROM organizations o
CROSS JOIN (VALUES
  ('head_of_processing', 'Head of Processing',
   'Leads the processing team: assigns case managers, approves overrides, closes and cancels files, sees processing reports.',
   70, 'all'),
  ('finance', 'Finance',
   'Records payments and instalments on processing files; approves commissions and refunds.',
   60, 'all'),
  ('compliance_officer', 'Compliance Officer',
   'Records KYC/AML checks (PEP, sanctions, source of funds) and can put a file on compliance hold.',
   60, 'all'),
  ('case_manager', 'Case Manager',
   'Runs processing files: moves stages, manages documents, logs authority correspondence.',
   30, 'own'),
  ('case_assistant', 'Case Assistant',
   'Supports case managers: uploads and verifies documents, chases clients, adds notes.',
   15, 'own')
) AS v(key, name, description, level, scope)
WHERE NOT EXISTS (SELECT 1 FROM roles r WHERE r.organization_id = o.id AND r.key = v.key);

-- Start from an Agent's CRM rights (adjustable in Roles & Permissions).
INSERT INTO role_menu_permissions (role_id, menu_key, can_view, can_create, can_edit, can_delete,
                                   can_export, can_assign, data_scope)
SELECT r.id, p.menu_key, p.can_view, p.can_create, p.can_edit, p.can_delete, p.can_export,
       p.can_assign, p.data_scope
FROM roles r
JOIN roles agent ON agent.organization_id = r.organization_id AND agent.key = 'agent'
JOIN role_menu_permissions p ON p.role_id = agent.id
WHERE r.key IN ('head_of_processing', 'finance', 'compliance_officer', 'case_manager', 'case_assistant')
ON CONFLICT DO NOTHING;

-- One alert engine ------------------------------------------------------------------------
ALTER TABLE compliance_reminders RENAME TO alerts;
ALTER TABLE alerts RENAME CONSTRAINT compliance_reminders_pkey TO alerts_pkey;
ALTER TABLE alerts RENAME CONSTRAINT uq_compliance_reminders_event_id_phase TO uq_alerts_event_id_phase;
ALTER TABLE alerts RENAME CONSTRAINT compliance_reminders_organization_id_fkey TO alerts_organization_id_fkey;
ALTER TABLE alerts RENAME CONSTRAINT compliance_reminders_event_id_fkey TO alerts_event_id_fkey;
ALTER TABLE alerts RENAME CONSTRAINT compliance_reminders_recipient_user_id_fkey TO alerts_recipient_user_id_fkey;
ALTER TABLE alerts RENAME CONSTRAINT compliance_reminders_task_id_fkey TO alerts_task_id_fkey;
ALTER INDEX ix_compliance_reminders_due RENAME TO ix_alerts_due;
ALTER INDEX ix_compliance_reminders_open RENAME TO ix_alerts_open;
ALTER TRIGGER trg_compliance_reminders_set_updated_at ON alerts RENAME TO trg_alerts_set_updated_at;

ALTER TABLE alerts
  ADD COLUMN source text NOT NULL DEFAULT 'business_formation',
  ADD COLUMN subject_type text,
  ADD COLUMN subject_id uuid,
  ADD COLUMN level text,
  ADD COLUMN title text,
  ADD COLUMN link text,
  ADD COLUMN escalation_step smallint NOT NULL DEFAULT 0,
  ADD COLUMN snooze_reason text,
  ALTER COLUMN event_id DROP NOT NULL,
  ADD CONSTRAINT ck_alerts_source CHECK (source IN ('business_formation', 'processing')),
  ADD CONSTRAINT ck_alerts_level CHECK (level IS NULL OR level IN ('info', 'amber', 'red')),
  ADD CONSTRAINT ck_alerts_business_formation_event
    CHECK (source <> 'business_formation' OR event_id IS NOT NULL);
CREATE INDEX ix_alerts_subject ON alerts (subject_type, subject_id) WHERE subject_id IS NOT NULL;
COMMENT ON TABLE alerts IS
  'Pop-up alerts for every module (bell, pop-up queue, escalation). Business Formation rows hang off a compliance cycle (event_id); other modules name their subject (subject_type, subject_id).';
COMMENT ON COLUMN alerts.escalation_step IS
  '0 = with the person it was raised for; 1 = their manager; 2 = next level (e.g. Director).';

-- Programmes ------------------------------------------------------------------------------
ALTER TABLE programs
  ADD COLUMN category text,
  ADD COLUMN agent_of_record_required boolean NOT NULL DEFAULT false,
  ADD COLUMN min_passport_validity_months smallint,
  ADD CONSTRAINT ck_programs_category CHECK (category IS NULL OR category IN (
    'cbi', 'rbi', 'business_visa', 'talent_visa', 'skilled', 'dnv', 'residency',
    'student', 'company', 'other')),
  ADD CONSTRAINT ck_programs_min_passport_validity
    CHECK (min_passport_validity_months IS NULL OR min_passport_validity_months BETWEEN 0 AND 120);
COMMENT ON COLUMN programs.category IS
  'Programme family; its short code goes into processing file numbers (e.g. TEG-CBI-2026-0142).';

-- Starting categories for TEG's programmes (editable in Settings > Customizations).
UPDATE programs SET category = v.category
FROM (VALUES
  ('AG_CBI', 'cbi'), ('DM_CBI', 'cbi'), ('GD_CBI', 'cbi'), ('KN_CBI', 'cbi'), ('LC_CBI', 'cbi'),
  ('NR_CBI', 'cbi'), ('SL_CBI', 'cbi'), ('ST_CBI', 'cbi'), ('TR_CBI', 'cbi'), ('VU_CBI', 'cbi'),
  ('CARIBBEAN', 'cbi'),
  ('GR_GV', 'rbi'), ('HU_GV', 'rbi'), ('IT_GV', 'rbi'), ('LV_GV', 'rbi'), ('PT_GV', 'rbi'),
  ('MT_PR', 'rbi'), ('AE_GV', 'rbi'), ('BR_RES', 'rbi'), ('USA_EB5', 'rbi'),
  ('USA_E2', 'business_visa'), ('UK_IFV', 'business_visa'), ('UK_INNOVATOR', 'business_visa'),
  ('IM_STARTUP', 'business_visa'), ('PT_D2', 'business_visa'), ('CA_SUV', 'business_visa'),
  ('ES_DNV', 'dnv'), ('PT_D8', 'dnv'), ('PT_D7', 'residency'),
  ('AU_SKILLED', 'skilled'), ('CA_SKILLED', 'skilled'), ('STUDENT', 'student'),
  ('BUSINESS_FORMATION', 'company'), ('BF_AE', 'company'), ('CBI_RBI', 'other')
) AS v(code, category)
WHERE programs.code = v.code AND programs.category IS NULL;

CREATE TABLE program_routes (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations (id),
  program_id          uuid NOT NULL REFERENCES programs (id),
  name                text NOT NULL,
  minimum_investment  numeric(14, 2),
  currency            char(3) NOT NULL DEFAULT 'USD',
  is_active           boolean NOT NULL DEFAULT true,
  sort_order          smallint NOT NULL DEFAULT 0,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_program_routes_name UNIQUE (program_id, name),
  CONSTRAINT ck_program_routes_currency CHECK (currency IN ('AED', 'USD', 'GBP', 'EUR', 'PKR', 'CAD')),
  CONSTRAINT ck_program_routes_minimum CHECK (minimum_investment IS NULL OR minimum_investment >= 0)
);
CREATE INDEX ix_program_routes_program_id ON program_routes (program_id, sort_order);
CREATE TRIGGER trg_program_routes_set_updated_at
  BEFORE UPDATE ON program_routes FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE program_routes IS
  'Investment options within a programme (donation, real estate, bond, EB-5 TEA project...), with the minimum investment.';
