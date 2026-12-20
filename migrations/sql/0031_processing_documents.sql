-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P3 (revision 0031), 20 Dec 2026.
-- * Document checklists per programme (Settings > Document Checklists): each document,
--   who provides it, required or optional, validity, apostille / translation /
--   certified copy, and whether it is the passport.
-- * File documents: each file gets the checklist per applicant (a copy, so later changes
--   to the checklist never alter a running file), with status, flags, issue and expiry
--   dates, and who verified it.
-- * Versions: every upload is kept (the file itself lives in Google Drive under
--   TEG Files / <Programme> / <File no.> - <Client> / <Applicant>).
-- * Stage gate: a stage can require all required documents to be verified before a file
--   enters it (off by default; a Head of Processing can override with a reason).
-- =============================================================================

-- Checklists ----------------------------------------------------------------------------------
CREATE TABLE document_requirements (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id    uuid NOT NULL REFERENCES organizations (id),
  program_id         uuid NOT NULL REFERENCES programs (id),
  position           smallint NOT NULL,
  name               text NOT NULL,
  notes              text,
  applies_to         text NOT NULL,
  is_required        boolean NOT NULL DEFAULT true,
  validity_count     smallint,
  validity_unit      text,
  needs_apostille    boolean NOT NULL DEFAULT false,
  needs_translation  boolean NOT NULL DEFAULT false,
  needs_certified    boolean NOT NULL DEFAULT false,
  is_passport        boolean NOT NULL DEFAULT false,
  created_by_user_id uuid REFERENCES users (id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  deleted_at         timestamptz,
  CONSTRAINT ck_document_requirements_applies_to CHECK (applies_to IN
    ('main', 'spouse', 'children', 'adult_dependants', 'dependants', 'everyone', 'file')),
  CONSTRAINT ck_document_requirements_validity CHECK (
    (validity_count IS NULL AND validity_unit IS NULL)
    OR (validity_count BETWEEN 1 AND 3650 AND validity_unit IN ('days', 'months', 'years'))),
  CONSTRAINT ck_document_requirements_name CHECK (length(btrim(name)) BETWEEN 1 AND 200)
);
COMMENT ON TABLE document_requirements IS
  'Document checklist per programme. applies_to: who provides it (file = once per file).';
COMMENT ON COLUMN document_requirements.validity_count IS
  'How long the document stays valid after its issue date (empty = it does not expire by age).';
COMMENT ON COLUMN document_requirements.is_passport IS
  'Checked against the programme''s minimum passport validity.';
CREATE INDEX ix_document_requirements_program ON document_requirements (program_id, position)
  WHERE deleted_at IS NULL;
CREATE TRIGGER trg_document_requirements_set_updated_at BEFORE UPDATE ON document_requirements
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Documents on a file -------------------------------------------------------------------------
ALTER TABLE processing_files ADD COLUMN drive_folder_id text;
ALTER TABLE applicants ADD COLUMN drive_folder_id text;
COMMENT ON COLUMN processing_files.drive_folder_id IS
  'Google Drive folder TEG Files / <Programme> / <File no.> - <Client> (made on first upload).';
COMMENT ON COLUMN applicants.drive_folder_id IS
  'Google Drive folder for this applicant''s documents, inside the file folder.';

CREATE TABLE file_documents (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id             uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  applicant_id        uuid REFERENCES applicants (id) ON DELETE CASCADE,
  requirement_id      uuid REFERENCES document_requirements (id),
  name                text NOT NULL,
  notes               text,
  is_required         boolean NOT NULL DEFAULT true,
  validity_count      smallint,
  validity_unit       text,
  needs_apostille     boolean NOT NULL DEFAULT false,
  needs_translation   boolean NOT NULL DEFAULT false,
  needs_certified     boolean NOT NULL DEFAULT false,
  is_passport         boolean NOT NULL DEFAULT false,
  status              text NOT NULL DEFAULT 'requested',
  status_reason       text,
  is_apostilled       boolean NOT NULL DEFAULT false,
  is_translated       boolean NOT NULL DEFAULT false,
  is_certified        boolean NOT NULL DEFAULT false,
  original_seen       boolean NOT NULL DEFAULT false,
  issued_on           date,
  expires_on          date,
  verified_by_user_id uuid REFERENCES users (id),
  verified_at         timestamptz,
  sort_order          smallint NOT NULL DEFAULT 0,
  created_from        text NOT NULL DEFAULT 'checklist',
  created_by_user_id  uuid REFERENCES users (id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  deleted_at          timestamptz,
  CONSTRAINT ck_file_documents_status CHECK (status IN
    ('requested', 'received', 'under_review', 'needs_correction', 'verified', 'submitted',
     'not_applicable')),
  CONSTRAINT ck_file_documents_reason CHECK (
    status NOT IN ('needs_correction', 'not_applicable') OR length(btrim(coalesce(status_reason, ''))) > 0),
  CONSTRAINT ck_file_documents_validity CHECK (
    (validity_count IS NULL AND validity_unit IS NULL)
    OR (validity_count BETWEEN 1 AND 3650 AND validity_unit IN ('days', 'months', 'years'))),
  CONSTRAINT ck_file_documents_created_from CHECK (created_from IN ('checklist', 'manual'))
);
COMMENT ON TABLE file_documents IS
  'A document on a processing file, per applicant (applicant_id empty = once per file). '
  'Copied from the programme checklist when the file opens or an applicant is added.';
CREATE INDEX ix_file_documents_file ON file_documents (file_id, applicant_id, sort_order);
-- A checklist item is copied once per applicant, even after it is removed from the file.
CREATE UNIQUE INDEX uq_file_documents_requirement
  ON file_documents (file_id, coalesce(applicant_id, '00000000-0000-0000-0000-000000000000'::uuid), requirement_id)
  WHERE requirement_id IS NOT NULL;
CREATE TRIGGER trg_file_documents_set_updated_at BEFORE UPDATE ON file_documents
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE file_document_versions (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  document_id         uuid NOT NULL REFERENCES file_documents (id) ON DELETE CASCADE,
  version             smallint NOT NULL,
  status              text NOT NULL DEFAULT 'pending',
  drive_folder_id     text NOT NULL,
  drive_file_id       text,
  file_name           text NOT NULL,
  mime_type           text NOT NULL,
  size_bytes          bigint NOT NULL,
  md5                 text,
  uploaded_by_user_id uuid REFERENCES users (id),
  uploaded_at         timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_file_document_versions_status CHECK (status IN ('pending', 'active'))
);
COMMENT ON TABLE file_document_versions IS
  'Every upload of a file document (pending until Drive confirms it). Old versions are kept.';
CREATE INDEX ix_file_document_versions_document ON file_document_versions (document_id, version);
CREATE UNIQUE INDEX uq_file_document_versions_drive ON file_document_versions (drive_file_id)
  WHERE drive_file_id IS NOT NULL;

-- Stage gate ----------------------------------------------------------------------------------
ALTER TABLE stage_template_stages
  ADD COLUMN documents_verified boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN stage_template_stages.documents_verified IS
  'Stage rule: all required documents must be verified before a file enters this stage.';

-- Menu: Settings > Document Checklists ---------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('settings.document_checklists', 'settings', 'Document Checklists',
   '/settings/document-checklists', 'file-check', 81, true);

-- Same rights as Processing Stages: the Super Admin edits, Administrator and Head of
-- Processing can look.
INSERT INTO role_menu_permissions
  (role_id, menu_key, can_view, can_create, can_edit, can_delete, can_export, can_assign, data_scope)
SELECT p.role_id, 'settings.document_checklists', p.can_view, p.can_create, p.can_edit,
       p.can_delete, p.can_export, p.can_assign, p.data_scope
FROM role_menu_permissions p
WHERE p.menu_key = 'settings.processing_stages'
ON CONFLICT DO NOTHING;
