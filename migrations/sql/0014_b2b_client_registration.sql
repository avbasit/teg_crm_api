-- =============================================================================
-- TEG CRM - B2B Collaborator Portal, phase B2: client registration (revision 0014)
-- Partners register clients; each attempt is checked against every lead and contact.
-- The first registration keeps the client while there is activity on the lead
-- (protection: organizations.settings.b2b.protection_months, default 12).
-- =============================================================================

ALTER TYPE lead_source ADD VALUE IF NOT EXISTS 'partner';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_registered';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_attribution_changed';

-- Set only while a partner holds the client (cleared or moved by an override).
ALTER TABLE leads
  ADD COLUMN partner_id            uuid REFERENCES partners(id),
  ADD COLUMN partner_engagement_id uuid REFERENCES partner_engagements(id),
  ADD COLUMN partner_registered_at timestamptz;
CREATE INDEX ix_leads_partner_id ON leads (partner_id) WHERE partner_id IS NOT NULL;
COMMENT ON COLUMN leads.partner_id IS
  'B2B partner credited with this client. Such leads are seen only by roles with b2b.clients.';

-- Every registration attempt, including the ones that matched an existing client.
CREATE TABLE partner_client_registrations (
  id                     uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id        uuid NOT NULL REFERENCES organizations(id),
  partner_id             uuid NOT NULL REFERENCES partners(id) ON DELETE CASCADE,
  engagement_id          uuid NOT NULL REFERENCES partner_engagements(id),
  program_id             uuid NOT NULL REFERENCES programs(id),
  lead_id                uuid REFERENCES leads(id),
  matched_lead_id        uuid REFERENCES leads(id),
  name_match_lead_id     uuid REFERENCES leads(id),
  client_name            text NOT NULL,
  phone_e164             text,
  email                  citext,
  nationality            text,
  residence_country      text,
  budget_text            text,
  notes                  text,
  match_keys             text[] NOT NULL DEFAULT '{}',
  outcome                text NOT NULL,
  resolution             text,
  resolution_reason      text,
  resolved_by_user_id    uuid REFERENCES users(id),
  resolved_at            timestamptz,
  registered_at          timestamptz NOT NULL DEFAULT now(),
  declaration_at         timestamptz NOT NULL,
  registered_by_partner_user_id uuid REFERENCES partner_users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_partner_client_registrations_outcome
    CHECK (outcome IN ('attributed', 'duplicate_partner', 'duplicate_direct')),
  CONSTRAINT ck_partner_client_registrations_resolution
    CHECK (resolution IS NULL OR resolution IN ('confirmed', 'overridden'))
);
CREATE INDEX ix_partner_client_registrations_partner_id
  ON partner_client_registrations (partner_id, registered_at DESC);
CREATE INDEX ix_partner_client_registrations_claims
  ON partner_client_registrations (organization_id, registered_at)
  WHERE outcome <> 'attributed';
CREATE TRIGGER trg_partner_client_registrations_set_updated_at BEFORE UPDATE
  ON partner_client_registrations FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE partner_client_registrations IS
  'Each client a partner registered: attributed, or matched to an existing client (a claim).';

-- Staff pages: Partner clients and Duplicate claims.
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('b2b.clients',    'b2b', 'Partner Clients',  '/b2b/clients',    'users-round', 48, true),
  ('b2b.duplicates', 'b2b', 'Duplicate Claims', '/b2b/duplicates', 'copy',        49, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('b2b.clients'), ('b2b.duplicates')) AS m(key)
ON CONFLICT DO NOTHING;

WITH matrix (role_key, menu_key, rights) AS (VALUES
  ('super_admin', 'b2b.clients', 'VCEDX'),    ('administrator', 'b2b.clients', 'VEX'),
  ('partnerships_manager', 'b2b.clients', 'VEX'),
  ('super_admin', 'b2b.duplicates', 'VCEDX'), ('administrator', 'b2b.duplicates', 'VE'),
  ('partnerships_manager', 'b2b.duplicates', 'VE')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    can_assign = false
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
