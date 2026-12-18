-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P1: core files (revision 0029), 18 Dec 2026.
-- * Stage lists per programme, versioned: a file keeps the version it was opened with,
--   so a Super Admin can change a programme's stages without breaking running files.
-- * Processing files (file number TEG-<CATEGORY>-<YEAR>-<NNNN>, never changes),
--   support staff, applicants, stage history, authority references and a timeline.
-- * Menus: Processing (My Files, All Files) and Settings > Processing Stages.
-- Starting stage lists come from the requirements document (version 1). Programmes
-- with no stage list cannot open files until a Super Admin adds one.
-- =============================================================================

-- The lead timeline shows when a processing file is opened for the client.
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'processing_file_opened';

-- Stage lists -------------------------------------------------------------------------------
CREATE TABLE stage_templates (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations (id),
  program_id          uuid NOT NULL REFERENCES programs (id),
  version             integer NOT NULL,
  is_current          boolean NOT NULL DEFAULT true,
  created_by_user_id  uuid REFERENCES users (id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_stage_templates_version UNIQUE (program_id, version),
  CONSTRAINT ck_stage_templates_version CHECK (version >= 1)
);
COMMENT ON TABLE stage_templates IS
  'A programme''s stage list. A new version is made when a list already used by files changes; files keep theirs.';
CREATE UNIQUE INDEX uq_stage_templates_current ON stage_templates (program_id) WHERE is_current;
CREATE TRIGGER trg_stage_templates_set_updated_at BEFORE UPDATE ON stage_templates
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE stage_template_stages (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  template_id         uuid NOT NULL REFERENCES stage_templates (id) ON DELETE CASCADE,
  position            smallint NOT NULL,
  name                text NOT NULL,
  expected_days       smallint,
  is_mandatory        boolean NOT NULL DEFAULT true,
  client_label        text,
  exit_criteria       text[] NOT NULL DEFAULT '{}',
  partner_milestone   text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_stage_template_stages_position UNIQUE (template_id, position),
  CONSTRAINT ck_stage_template_stages_days CHECK (expected_days IS NULL OR expected_days BETWEEN 0 AND 3650),
  CONSTRAINT ck_stage_template_stages_milestone CHECK (
    partner_milestone IS NULL OR partner_milestone IN
    ('stage_1', 'stage_2', 'stage_3', 'stage_4', 'stage_5', 'stage_6', 'stage_7', 'stage_8'))
);
COMMENT ON COLUMN stage_template_stages.exit_criteria IS
  'Checklist the case manager ticks before the file leaves this stage.';
COMMENT ON COLUMN stage_template_stages.partner_milestone IS
  'B2B: the partner''s client moves to this milestone when the file reaches the stage.';
CREATE TRIGGER trg_stage_template_stages_set_updated_at BEFORE UPDATE ON stage_template_stages
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Files ------------------------------------------------------------------------------------
CREATE TABLE processing_file_counters (
  organization_id  uuid NOT NULL REFERENCES organizations (id),
  code             text NOT NULL,
  year             smallint NOT NULL,
  last_number      integer NOT NULL DEFAULT 0,
  PRIMARY KEY (organization_id, code, year)
);
COMMENT ON TABLE processing_file_counters IS 'Last file number used per category code and year.';

CREATE TABLE processing_files (
  id                      uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id         uuid NOT NULL REFERENCES organizations (id),
  file_number             text NOT NULL,
  program_id              uuid NOT NULL REFERENCES programs (id),
  route_id                uuid REFERENCES program_routes (id),
  stage_template_id       uuid NOT NULL REFERENCES stage_templates (id),
  current_stage_id        uuid REFERENCES stage_template_stages (id),
  stage_entered_at        timestamptz NOT NULL DEFAULT now(),
  status                  text NOT NULL DEFAULT 'active',
  office_id               uuid REFERENCES staff_locations (id),
  lead_id                 uuid REFERENCES leads (id),
  contact_id              uuid REFERENCES contacts (id),
  client_name             text NOT NULL,
  sales_owner_user_id     uuid REFERENCES users (id),
  case_manager_user_id    uuid REFERENCES users (id),
  partner_id              uuid REFERENCES partners (id),
  agent_of_record         text,
  priority                text NOT NULL DEFAULT 'normal',
  opened_at               timestamptz NOT NULL DEFAULT now(),
  target_submission_date  date,
  closed_at               timestamptz,
  close_reason            text,
  created_by_user_id      uuid REFERENCES users (id),
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_processing_files_number UNIQUE (organization_id, file_number),
  CONSTRAINT ck_processing_files_status CHECK (status IN
    ('draft', 'active', 'on_hold_client', 'on_hold_compliance', 'submitted', 'decision_received',
     'completed', 'withdrawn', 'refused', 'cancelled')),
  CONSTRAINT ck_processing_files_priority CHECK (priority IN ('normal', 'high', 'urgent'))
);
COMMENT ON TABLE processing_files IS 'One application being processed (Processing & Tracking).';
COMMENT ON COLUMN processing_files.status IS 'Separate from the stage, so reporting stays clean.';
CREATE INDEX ix_processing_files_lead ON processing_files (lead_id);
CREATE INDEX ix_processing_files_contact ON processing_files (contact_id);
CREATE INDEX ix_processing_files_case_manager ON processing_files (case_manager_user_id);
CREATE INDEX ix_processing_files_sales_owner ON processing_files (sales_owner_user_id);
CREATE INDEX ix_processing_files_list ON processing_files (organization_id, opened_at DESC);
CREATE TRIGGER trg_processing_files_set_updated_at BEFORE UPDATE ON processing_files
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE FUNCTION keep_processing_file_number() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.file_number IS DISTINCT FROM OLD.file_number THEN
    RAISE EXCEPTION 'A processing file number never changes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_processing_files_keep_number BEFORE UPDATE ON processing_files
  FOR EACH ROW EXECUTE FUNCTION keep_processing_file_number();

CREATE TABLE processing_file_staff (
  file_id     uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  user_id     uuid NOT NULL REFERENCES users (id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (file_id, user_id)
);
COMMENT ON TABLE processing_file_staff IS 'Support staff (case assistants) named on a file.';
CREATE INDEX ix_processing_file_staff_user ON processing_file_staff (user_id);

CREATE TABLE applicants (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id          uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  contact_id       uuid REFERENCES contacts (id),
  full_name        text NOT NULL,
  relationship     text NOT NULL,
  date_of_birth    date,
  nationality      char(2),
  passport_number  text,
  passport_expiry  date,
  is_included      boolean NOT NULL DEFAULT true,
  sort_order       smallint NOT NULL DEFAULT 0,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_applicants_relationship CHECK (relationship IN ('main', 'spouse', 'child', 'parent', 'sibling'))
);
COMMENT ON TABLE applicants IS 'Main applicant and dependants on a file.';
CREATE UNIQUE INDEX uq_applicants_main ON applicants (file_id) WHERE relationship = 'main';
CREATE INDEX ix_applicants_file ON applicants (file_id, sort_order);
CREATE TRIGGER trg_applicants_set_updated_at BEFORE UPDATE ON applicants
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE stage_history (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id            uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  from_stage_id      uuid REFERENCES stage_template_stages (id),
  to_stage_id        uuid NOT NULL REFERENCES stage_template_stages (id),
  kind               text NOT NULL,
  moved_by_user_id   uuid REFERENCES users (id),
  moved_at           timestamptz NOT NULL DEFAULT now(),
  days_in_previous   integer,
  comment            text,
  override_reason    text,
  checked            text[] NOT NULL DEFAULT '{}',
  CONSTRAINT ck_stage_history_kind CHECK (kind IN ('opened', 'forward', 'backward', 'override'))
);
COMMENT ON TABLE stage_history IS 'Every stage move on a file.';
CREATE INDEX ix_stage_history_file ON stage_history (file_id, moved_at);

CREATE TABLE authority_references (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id             uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  kind                text NOT NULL,
  value               text NOT NULL,
  issued_on           date,
  notes               text,
  created_by_user_id  uuid REFERENCES users (id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_authority_references_kind CHECK (kind IN
    ('receipt', 'ciu_file_number', 'i526e_receipt', 'visa_application_number', 'other'))
);
COMMENT ON TABLE authority_references IS 'Government numbers on a file (receipt, CIU file no., I-526E receipt...).';
CREATE INDEX ix_authority_references_file ON authority_references (file_id);

CREATE TABLE file_activities (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id          uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  user_id          uuid REFERENCES users (id),
  type             text NOT NULL,
  body             text,
  meta             jsonb NOT NULL DEFAULT '{}',
  visibility       text NOT NULL DEFAULT 'internal',
  target_user_id   uuid REFERENCES users (id),
  occurred_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_file_activities_visibility CHECK (visibility IN ('internal', 'partner', 'client'))
);
COMMENT ON TABLE file_activities IS 'File timeline: notes, stage moves, status changes, assignments.';
COMMENT ON COLUMN file_activities.target_user_id IS 'Who an assignment was given to (their notification bell).';
CREATE INDEX ix_file_activities_file ON file_activities (file_id, occurred_at DESC);
CREATE INDEX ix_file_activities_target ON file_activities (target_user_id, occurred_at DESC)
  WHERE target_user_id IS NOT NULL;

-- Starting stage lists (version 1, from the requirements document) ---------------------------
CREATE TEMPORARY TABLE seed_stages (grp text, position smallint, name text, mandatory boolean);
INSERT INTO seed_stages (grp, position, name, mandatory)
SELECT g.grp, s.ord::smallint, s.name, NOT (s.name LIKE 'RFE%' OR s.name LIKE 'Contact-point%')
FROM (VALUES
  ('cbi', ARRAY['Onboarding', 'Document collection', 'Compliance pre-check', 'File compiled',
                'Submitted to unit', 'Due diligence in progress', 'Approval in principle',
                'Investment / donation paid', 'Oath / certificate', 'Passport issued',
                'Delivered to client']),
  ('eb5', ARRAY['Onboarding', 'Source-of-funds tracing', 'Project selected', 'Investment wired',
                'I-526E filed', 'Receipt', 'RFE (if any)', 'I-526E approved',
                'Consular processing / adjustment of status', 'Conditional green card',
                'I-829 filed', 'Permanent green card']),
  ('e2',  ARRAY['Onboarding', 'Business plan / entity setup', 'Investment made',
                'Petition / DS-160 prepared', 'Filed', 'Interview scheduled', 'Decision',
                'Visa issued', 'Renewal due']),
  ('eu',  ARRAY['Onboarding', 'Property / investment selected', 'Tax number and bank account',
                'Investment completed', 'Application filed', 'Biometrics', 'Decision',
                'Residence card issued', 'Renewal due']),
  ('uae', ARRAY['Onboarding', 'Eligibility route confirmed', 'Documents', 'Nomination / approval',
                'Entry permit', 'Medical and Emirates ID biometrics', 'Visa stamped', 'Renewal due']),
  ('uk',  ARRAY['Onboarding', 'Business plan / evidence prep', 'Endorsement application',
                'Endorsement decision', 'Visa application', 'Biometrics', 'Decision', 'BRP / eVisa',
                'Contact-point meetings (Innovator)']),
  ('iom', ARRAY['Onboarding', 'Business plan', 'Endorsement', 'Visa application', 'Decision']),
  ('generic', ARRAY['Onboarding', 'Document collection', 'Application prepared', 'Application filed',
                    'Biometrics / medicals', 'Decision', 'Visa issued', 'Delivered to client'])
) AS g(grp, stages)
CROSS JOIN LATERAL unnest(g.stages) WITH ORDINALITY AS s(name, ord);

-- Which list each programme starts with (general entries such as "Citizenship / Residency by
-- Investment", "Caribbean Citizenship by Investment" and Business Formation get none).
CREATE TEMPORARY TABLE seed_programs (code text, grp text);
INSERT INTO seed_programs (code, grp) VALUES
  ('AG_CBI', 'cbi'), ('DM_CBI', 'cbi'), ('GD_CBI', 'cbi'), ('KN_CBI', 'cbi'), ('LC_CBI', 'cbi'),
  ('NR_CBI', 'cbi'), ('SL_CBI', 'cbi'), ('ST_CBI', 'cbi'), ('TR_CBI', 'cbi'), ('VU_CBI', 'cbi'),
  ('USA_EB5', 'eb5'), ('USA_E2', 'e2'),
  ('GR_GV', 'eu'), ('PT_GV', 'eu'), ('LV_GV', 'eu'), ('MT_PR', 'eu'), ('ES_DNV', 'eu'),
  ('HU_GV', 'eu'), ('IT_GV', 'eu'), ('PT_D2', 'eu'), ('PT_D7', 'eu'), ('PT_D8', 'eu'),
  ('BR_RES', 'eu'),
  ('AE_GV', 'uae'), ('UK_IFV', 'uk'), ('UK_INNOVATOR', 'uk'), ('IM_STARTUP', 'iom'),
  ('CA_SUV', 'generic'), ('CA_SKILLED', 'generic'), ('AU_SKILLED', 'generic'), ('STUDENT', 'generic');

INSERT INTO stage_templates (organization_id, program_id, version, is_current)
SELECT p.organization_id, p.id, 1, true
FROM programs p JOIN seed_programs sp ON sp.code = p.code;

-- Stages 2-9 move a partner's client through "Process stage 1-8" (adjustable per stage).
INSERT INTO stage_template_stages (template_id, position, name, is_mandatory, partner_milestone)
SELECT t.id, s.position, s.name, s.mandatory,
       CASE WHEN s.position BETWEEN 2 AND 9 THEN 'stage_' || (s.position - 1) END
FROM stage_templates t
JOIN programs p ON p.id = t.program_id
JOIN seed_programs sp ON sp.code = p.code
JOIN seed_stages s ON s.grp = sp.grp;

DROP TABLE seed_stages;
DROP TABLE seed_programs;

-- Menus and rights ---------------------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing',                  NULL,         'Processing',        NULL,                           'folder-kanban', 36, true),
  ('processing.my_files',         'processing', 'My Files',          '/processing/my-files',         'folder-open',   37, true),
  ('processing.files',            'processing', 'All Files',         '/processing/files',            'list',          38, true),
  ('settings.processing_stages',  'settings',   'Processing Stages', '/settings/processing-stages',  'list-ordered',  80, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('processing.my_files'), ('processing.files'), ('settings.processing_stages')) AS m(key)
ON CONFLICT DO NOTHING;

-- V view, C open files, E work on files, D delete, X export, A assign case managers,
-- override stage rules, close and reopen files. Scope: own = files you manage, support or sold.
WITH matrix (role_key, menu_key, rights, scope) AS (VALUES
  ('super_admin',        'processing.files', 'VCEDXA', 'all'),
  ('administrator',      'processing.files', 'VCEXA',  'all'),
  ('head_of_processing', 'processing.files', 'VCEXA',  'all'),
  ('case_manager',       'processing.files', 'VCE',    'own'),
  ('case_assistant',     'processing.files', 'VE',     'own'),
  ('finance',            'processing.files', 'V',      'all'),
  ('compliance_officer', 'processing.files', 'V',      'all'),
  ('head_of_sales',      'processing.files', 'VC',     'all'),
  ('sales_manager',      'processing.files', 'VC',     'team'),
  ('agent',              'processing.files', 'VC',     'own'),
  ('partnerships_manager', 'processing.files', 'V',    'all'),
  ('super_admin',        'processing.my_files', 'V', 'own'),
  ('administrator',      'processing.my_files', 'V', 'own'),
  ('head_of_processing', 'processing.my_files', 'V', 'own'),
  ('case_manager',       'processing.my_files', 'V', 'own'),
  ('case_assistant',     'processing.my_files', 'V', 'own'),
  ('head_of_sales',      'processing.my_files', 'V', 'own'),
  ('sales_manager',      'processing.my_files', 'V', 'own'),
  ('agent',              'processing.my_files', 'V', 'own'),
  ('super_admin',        'settings.processing_stages', 'VCED', 'all'),
  ('administrator',      'settings.processing_stages', 'V',    'all'),
  ('head_of_processing', 'settings.processing_stages', 'V',    'all')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    can_assign = position('A' IN m.rights) > 0,
    data_scope = m.scope::data_scope
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
