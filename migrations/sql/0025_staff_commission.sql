-- =============================================================================
-- TEG CRM - commission for TEG staff (revision 0025), 12 Dec 2026.
-- A standard commission rate per programme, plus an optional rate for one staff
-- member. Commission is worked out from each Deal Closed lead's deal value, using the
-- rate in force on the day the deal closed. Not connected with B2B partner commission.
-- Only Super Admin changes rates; every staff member sees their own commission
-- (managers their team, admins everyone, following the role's data scope).
-- =============================================================================

CREATE TABLE staff_commission_rates (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations (id),
  user_id             uuid REFERENCES users (id) ON DELETE CASCADE,
  program_id          uuid NOT NULL REFERENCES programs (id),
  rate_type           text NOT NULL,
  rate_value          numeric(12, 2) NOT NULL DEFAULT 0,
  currency            char(3),
  notes               text,
  is_active           boolean NOT NULL DEFAULT true,
  ended_at            timestamptz,
  changed_by_user_id  uuid REFERENCES users (id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_staff_commission_rates_type CHECK (rate_type IN ('percent', 'fixed', 'none')),
  CONSTRAINT ck_staff_commission_rates_value CHECK (rate_value >= 0 AND (rate_type <> 'percent' OR rate_value <= 100)),
  CONSTRAINT ck_staff_commission_rates_currency CHECK (rate_type <> 'fixed' OR currency IS NOT NULL)
);
COMMENT ON TABLE staff_commission_rates IS 'Staff commission: user_id NULL = standard rate for the programme. Old versions are kept (is_active false, ended_at set) so past deals use the rate in force when they closed.';
CREATE UNIQUE INDEX uq_staff_commission_rates_standard
  ON staff_commission_rates (organization_id, program_id) WHERE user_id IS NULL AND is_active;
CREATE UNIQUE INDEX uq_staff_commission_rates_user
  ON staff_commission_rates (user_id, program_id) WHERE user_id IS NOT NULL AND is_active;
CREATE INDEX ix_staff_commission_rates_org ON staff_commission_rates (organization_id, program_id);
CREATE TRIGGER trg_staff_commission_rates_updated_at BEFORE UPDATE ON staff_commission_rates
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Staff page: Staff Commission (top level). Every role can view (within its data scope);
-- only Super Admin can change rates.
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('staff_commission', NULL, 'Staff Commission', '/staff-commission', 'badge-dollar-sign', 43, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, 'staff_commission' FROM roles r
ON CONFLICT DO NOTHING;

UPDATE role_menu_permissions p
SET can_view = true
FROM roles r
WHERE p.role_id = r.id AND p.menu_key = 'staff_commission';

UPDATE role_menu_permissions p
SET can_create = true, can_edit = true, can_delete = true
FROM roles r
WHERE p.role_id = r.id AND p.menu_key = 'staff_commission' AND r.key = 'super_admin';
