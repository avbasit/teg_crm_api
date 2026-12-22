-- =============================================================================
-- 0039 Processing P8 part 2a: renewals and the Business Formation link.
-- Renewals (PR-S6, decided 22 Dec 2026): each applicant gets a "Valid until"
-- date (visa, residence card or passport issued); reminders go to the case
-- manager and sales owner 90, 60 and 30 days before, and to the Head of
-- Processing at 30 days if no renewal file is open. "Open renewal file" copies
-- the applicants and the documents still valid into a new file.
-- BF link (PR-I3): programmes that need a company (E-2, L-1A, UK Innovator,
-- UAE investor) link a file to its business_entities record.
-- =============================================================================

ALTER TABLE applicants ADD COLUMN valid_until date;
COMMENT ON COLUMN applicants.valid_until
  IS 'When the visa, residence card or passport issued to this applicant expires (renewals).';

ALTER TABLE processing_files
  ADD COLUMN renewal_of_file_id  uuid REFERENCES processing_files (id) ON DELETE SET NULL,
  ADD COLUMN business_entity_id  uuid REFERENCES business_entities (id) ON DELETE SET NULL;
COMMENT ON COLUMN processing_files.renewal_of_file_id
  IS 'The earlier file this file renews (Open renewal file).';
COMMENT ON COLUMN processing_files.business_entity_id
  IS 'The company (Business Formation) the application relies on.';
CREATE INDEX ix_processing_files_renewal_of ON processing_files (renewal_of_file_id)
  WHERE renewal_of_file_id IS NOT NULL;
CREATE INDEX ix_processing_files_business_entity ON processing_files (business_entity_id)
  WHERE business_entity_id IS NOT NULL;
CREATE INDEX ix_applicants_valid_until ON applicants (valid_until)
  WHERE valid_until IS NOT NULL;

ALTER TABLE programs ADD COLUMN needs_company boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN programs.needs_company
  IS 'Files on this programme link to a company from Business Formation.';

INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.renewals', 'processing', 'Renewals', '/processing/renewals', 'refresh-cw', 44, true);

-- Renewals: whoever sees the Pipeline sees renewals of the files in their scope.
INSERT INTO role_menu_permissions (role_id, menu_key, can_view, data_scope)
SELECT p.role_id, 'processing.renewals', p.can_view, p.data_scope
FROM role_menu_permissions p
WHERE p.menu_key = 'processing.board'
ON CONFLICT DO NOTHING;
