-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P2 (revision 0030), 19 Dec 2026.
-- * Stage rules: entering a stage can create a task (for the case manager, or the
--   Head of Processing when the file has none), notify people, and sets the stage's
--   due date from its expected days.
-- * File tasks: the tasks table also holds tasks on a processing file (shown in My Tasks).
-- * Hand-over time: when the deal was won, kept on the file (won -> file opened).
-- * Import of files in progress: an "imported" stage history kind and the old sheet reference.
-- * Portugal D2 and Dominica CBI get TEG's own stages (from the processing sheet), only
--   where the starting list is untouched and no file uses it.
-- * Menu: Processing > Pipeline (board per programme).
-- =============================================================================

ALTER TYPE task_type ADD VALUE IF NOT EXISTS 'processing';

-- Stage rules -------------------------------------------------------------------------------
ALTER TABLE stage_template_stages
  ADD COLUMN task_title     text,
  ADD COLUMN task_due_days  smallint,
  ADD COLUMN notify         text[] NOT NULL DEFAULT '{}',
  ADD CONSTRAINT ck_stage_template_stages_task_days
    CHECK (task_due_days IS NULL OR task_due_days BETWEEN 0 AND 365),
  ADD CONSTRAINT ck_stage_template_stages_notify
    CHECK (notify <@ ARRAY['case_manager', 'sales_owner', 'head_of_processing']::text[]);
COMMENT ON COLUMN stage_template_stages.task_title IS
  'Stage rule: a task created when a file enters the stage (none when empty).';
COMMENT ON COLUMN stage_template_stages.task_due_days IS
  'Stage rule: the task is due this many days after the file enters the stage (empty = expected days).';
COMMENT ON COLUMN stage_template_stages.notify IS
  'Stage rule: who gets a notification when a file enters the stage.';

-- Files ------------------------------------------------------------------------------------
ALTER TABLE processing_files
  ADD COLUMN stage_due_on  date,
  ADD COLUMN deal_won_at   timestamptz,
  ADD COLUMN legacy_ref    text;
COMMENT ON COLUMN processing_files.stage_due_on IS
  'When the current stage should be finished (entered + expected days, Dubai date).';
COMMENT ON COLUMN processing_files.deal_won_at IS 'When the lead was won (hand-over time = opened_at - deal_won_at).';
COMMENT ON COLUMN processing_files.legacy_ref IS 'Where an imported file came from, e.g. "Portugal D2 #1".';
CREATE UNIQUE INDEX uq_processing_files_legacy_ref ON processing_files (organization_id, legacy_ref)
  WHERE legacy_ref IS NOT NULL;

UPDATE processing_files f
SET stage_due_on = (f.stage_entered_at AT TIME ZONE 'Asia/Dubai')::date + s.expected_days
FROM stage_template_stages s
WHERE s.id = f.current_stage_id AND s.expected_days IS NOT NULL;

UPDATE processing_files f
SET deal_won_at = w.won_at
FROM (
  SELECT pf.id, max(a.occurred_at) AS won_at
  FROM processing_files pf
  JOIN activities a ON a.lead_id = pf.lead_id AND a.type = 'status_change'
  JOIN lead_statuses ls ON ls.id = a.to_status_id AND ls.is_won
  WHERE a.occurred_at <= pf.opened_at
  GROUP BY pf.id
) w
WHERE w.id = f.id;

ALTER TABLE stage_history DROP CONSTRAINT ck_stage_history_kind;
ALTER TABLE stage_history ADD CONSTRAINT ck_stage_history_kind
  CHECK (kind IN ('opened', 'forward', 'backward', 'override', 'imported'));

ALTER TABLE file_activities ADD COLUMN notified_user_ids uuid[] NOT NULL DEFAULT '{}';
COMMENT ON COLUMN file_activities.notified_user_ids IS 'Stage rules: who this entry notifies (their bell).';
CREATE INDEX ix_file_activities_notified ON file_activities USING gin (notified_user_ids);

-- File tasks -------------------------------------------------------------------------------
ALTER TABLE tasks ALTER COLUMN lead_id DROP NOT NULL;
ALTER TABLE tasks
  ADD COLUMN file_id       uuid REFERENCES processing_files (id) ON DELETE CASCADE,
  ADD COLUMN title         text,
  ADD COLUMN created_from  text NOT NULL DEFAULT 'manual',
  ADD CONSTRAINT ck_tasks_subject CHECK (lead_id IS NOT NULL OR file_id IS NOT NULL),
  ADD CONSTRAINT ck_tasks_created_from CHECK (created_from IN ('manual', 'stage_rule'));
COMMENT ON COLUMN tasks.file_id IS 'A task on a processing file (no lead: it stays out of the sales follow-ups).';
COMMENT ON COLUMN tasks.created_from IS 'manual, or stage_rule (made when the file entered a stage).';
CREATE INDEX ix_tasks_file ON tasks (file_id) WHERE file_id IS NOT NULL;
COMMENT ON TABLE tasks IS
  'Follow-ups on a lead, or tasks on a processing file. Status is derived from due_at and completed_at.';

-- TEG's own stages for Portugal D2 and Dominica CBI (from the processing sheet) ------------
CREATE TEMPORARY TABLE teg_stages (code text, position smallint, name text, mandatory boolean, milestone text);
INSERT INTO teg_stages (code, position, name, mandatory, milestone) VALUES
  ('PT_D2',   1, 'NIF',                           true,  'stage_1'),
  ('PT_D2',   2, 'Company formation',             false, NULL),
  ('PT_D2',   3, 'Personal bank account',         true,  'stage_2'),
  ('PT_D2',   4, 'Company bank account',          false, NULL),
  ('PT_D2',   5, 'Funds transfer',                true,  'stage_3'),
  ('PT_D2',   6, 'Business plan',                 false, NULL),
  ('PT_D2',   7, 'Tenancy contract',              false, 'stage_4'),
  ('PT_D2',   8, 'CPRC update',                   true,  'stage_5'),
  ('PT_D2',   9, 'File for submission',           true,  'stage_6'),
  ('PT_D2',  10, 'Submission',                    true,  'stage_7'),
  ('PT_D2',  11, 'Result',                        true,  'stage_8'),
  ('PT_D2',  12, 'Appeal (if needed)',            false, NULL),
  ('PT_D2',  13, 'Appeal result',                 false, NULL),
  ('DM_CBI',  1, 'File preparation',              true,  'stage_1'),
  ('DM_CBI',  2, 'Due diligence submission',      true,  'stage_2'),
  ('DM_CBI',  3, 'Interview call',                true,  'stage_3'),
  ('DM_CBI',  4, 'Approval in principle',         true,  'stage_4'),
  ('DM_CBI',  5, 'Funds transfer',                true,  'stage_5'),
  ('DM_CBI',  6, 'Certificate of naturalization', true,  'stage_6'),
  ('DM_CBI',  7, 'Passport',                      true,  'stage_7');

-- Only the untouched starting lists (version 1 names from 0029) with no file on them.
CREATE TEMPORARY TABLE teg_targets AS
SELECT t.id AS template_id, p.code
FROM stage_templates t
JOIN programs p ON p.id = t.program_id
WHERE t.is_current
  AND p.code IN ('PT_D2', 'DM_CBI')
  AND NOT EXISTS (SELECT 1 FROM processing_files f WHERE f.stage_template_id = t.id)
  AND (SELECT array_agg(s.name ORDER BY s.position) FROM stage_template_stages s WHERE s.template_id = t.id)
      = CASE p.code
          WHEN 'PT_D2' THEN ARRAY['Onboarding', 'Property / investment selected', 'Tax number and bank account',
                                  'Investment completed', 'Application filed', 'Biometrics', 'Decision',
                                  'Residence card issued', 'Renewal due']
          ELSE ARRAY['Onboarding', 'Document collection', 'Compliance pre-check', 'File compiled',
                     'Submitted to unit', 'Due diligence in progress', 'Approval in principle',
                     'Investment / donation paid', 'Oath / certificate', 'Passport issued',
                     'Delivered to client']
        END;

DELETE FROM stage_template_stages WHERE template_id IN (SELECT template_id FROM teg_targets);
INSERT INTO stage_template_stages (template_id, position, name, is_mandatory, partner_milestone)
SELECT t.template_id, s.position, s.name, s.mandatory, s.milestone
FROM teg_targets t JOIN teg_stages s ON s.code = t.code;

DROP TABLE teg_stages;
DROP TABLE teg_targets;

-- Menu: Processing > Pipeline --------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.board', 'processing', 'Pipeline', '/processing/board', 'kanban', 39, true);

-- Whoever can see All Files can see the board, with the same scope (moves use All Files rights).
INSERT INTO role_menu_permissions (role_id, menu_key, can_view, data_scope)
SELECT p.role_id, 'processing.board', p.can_view, p.data_scope
FROM role_menu_permissions p
WHERE p.menu_key = 'processing.files'
ON CONFLICT DO NOTHING;
