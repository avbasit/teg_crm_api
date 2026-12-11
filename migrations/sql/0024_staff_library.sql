-- =============================================================================
-- TEG CRM - marketing material for TEG staff (revision 0024), 11 Dec 2026.
-- A library every staff member can browse, separate from the partner (B2B) material.
-- The files live on the Shared Drive under "Staff Marketing Material"; the folders and
-- subfolders there are mirrored as they are. Super Admins, Administrators and Marketing
-- Managers can upload, create folders and remove files in the CRM; files added in Drive
-- are picked up automatically.
-- =============================================================================

CREATE TABLE library_items (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id    uuid NOT NULL REFERENCES organizations (id),
  drive_id           text,
  parent_drive_id    text NOT NULL,
  is_folder          boolean NOT NULL DEFAULT false,
  name               text NOT NULL,
  mime_type          text,
  size_bytes         bigint,
  md5                text,
  status             text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'removed')),
  source             text NOT NULL CHECK (source IN ('upload', 'drive')),
  created_by_user_id uuid REFERENCES users (id),
  removed_at         timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_library_items_drive ON library_items (drive_id) WHERE drive_id IS NOT NULL;
CREATE INDEX ix_library_items_active ON library_items (organization_id) WHERE status = 'active';
CREATE TRIGGER trg_library_items_updated_at BEFORE UPDATE ON library_items
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Staff page: Marketing Material (top level, every role can view).
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('marketing_material', NULL, 'Marketing Material', '/marketing-material', 'folder-open', 42, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, 'marketing_material' FROM roles r
ON CONFLICT DO NOTHING;

UPDATE role_menu_permissions p
SET can_view = true
FROM roles r
WHERE p.role_id = r.id AND p.menu_key = 'marketing_material';

UPDATE role_menu_permissions p
SET can_create = true, can_edit = true, can_delete = true
FROM roles r
WHERE p.role_id = r.id AND p.menu_key = 'marketing_material'
  AND r.key IN ('super_admin', 'administrator', 'marketing_manager');

-- The partner page keeps its rights but gets a distinct name in the sidebar.
UPDATE app_menus SET label = 'Partner Material' WHERE key = 'b2b.marketing';
