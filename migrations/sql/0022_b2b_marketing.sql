-- =============================================================================
-- TEG CRM - marketing material for partners (revision 0022), 9 Dec 2026.
-- Per programme: white-label flyers and TEG's process flow document (PDF). Files live
-- in the B2B Shared Drive under "Marketing Material/<programme>/Flyers|Process flow";
-- staff upload in the CRM or drop files into those folders and the CRM picks them up.
-- Partners see the material of the programmes in their active agreements, after
-- accepting the usage terms once.
-- =============================================================================

CREATE TABLE marketing_materials (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations (id),
  program_id          uuid NOT NULL REFERENCES programs (id),
  kind                text NOT NULL CHECK (kind IN ('flyer', 'process_flow')),
  title               text NOT NULL,
  file_name           text NOT NULL,
  size_bytes          bigint,
  md5                 text,
  drive_file_id       text,
  status              text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'removed')),
  source              text NOT NULL CHECK (source IN ('upload', 'drive')),
  uploaded_by_user_id uuid REFERENCES users (id),
  removed_at          timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_marketing_materials_drive_file ON marketing_materials (drive_file_id)
  WHERE drive_file_id IS NOT NULL;
CREATE INDEX ix_marketing_materials_program ON marketing_materials (organization_id, program_id)
  WHERE status = 'active';
CREATE TRIGGER trg_marketing_materials_updated_at BEFORE UPDATE ON marketing_materials
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE marketing_downloads (
  id              uuid PRIMARY KEY DEFAULT uuidv7(),
  material_id     uuid NOT NULL REFERENCES marketing_materials (id) ON DELETE CASCADE,
  partner_id      uuid NOT NULL REFERENCES partners (id) ON DELETE CASCADE,
  partner_user_id uuid REFERENCES partner_users (id) ON DELETE SET NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_marketing_downloads_material ON marketing_downloads (material_id);

ALTER TABLE partners
  ADD COLUMN marketing_terms_accepted_at timestamptz,
  ADD COLUMN marketing_terms_accepted_by uuid REFERENCES partner_users (id) ON DELETE SET NULL;

-- Staff page: B2B Partners > Marketing Material.
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('b2b.marketing', 'b2b', 'Marketing Material', '/b2b/marketing', 'megaphone', 50, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, 'b2b.marketing' FROM roles r
ON CONFLICT DO NOTHING;

UPDATE role_menu_permissions p
SET can_view = true, can_create = true, can_edit = true, can_delete = true
FROM roles r
WHERE p.role_id = r.id AND p.menu_key = 'b2b.marketing'
  AND r.key IN ('super_admin', 'administrator', 'partnerships_manager');
