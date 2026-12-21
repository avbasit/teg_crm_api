-- =============================================================================
-- 0038 Processing P8 part 1: management reports and Archive offline.
-- Reports: files by month, outcomes, stage times, hand-over, workload, money,
-- partners; downloadable as Excel. Archive offline (decided 22 Dec 2026): a
-- completed, refused or withdrawn file's documents are downloaded as one zip for
-- TEG's hard drive, then moved out of Google Drive; the file record stays.
-- =============================================================================

ALTER TABLE processing_files
  ADD COLUMN archived_at          timestamptz,
  ADD COLUMN archived_by_user_id  uuid REFERENCES users (id),
  ADD COLUMN archived_documents   integer,
  ADD CONSTRAINT ck_processing_files_archived
    CHECK (archived_at IS NULL OR status IN ('completed', 'refused', 'withdrawn'));
COMMENT ON COLUMN processing_files.archived_at
  IS 'Documents downloaded for the hard drive and moved out of Google Drive (Archive offline).';
COMMENT ON COLUMN processing_files.archived_documents
  IS 'How many files were in the archive zip.';

INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.reports', 'processing', 'Reports', '/processing/reports', 'chart-pie', 43, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, 'processing.reports' FROM roles r
ON CONFLICT DO NOTHING;

-- processing.reports: V see the reports (money only with processing.payments V), X download Excel.
WITH matrix (role_key, rights) AS (VALUES
  ('super_admin',        'VX'),
  ('administrator',      'VX'),
  ('head_of_processing', 'VX'),
  ('finance',            'VX')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    data_scope = 'all'
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = 'processing.reports';
