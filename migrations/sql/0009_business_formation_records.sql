-- =============================================================================
-- TEG CRM - Business Formation, phase 1: company records (revision 0009)
-- Requirements: docs/Business Formation (28 Nov 2026); decisions 6 Dec 2026.
-- =============================================================================

-- Programmes can be flagged as company-setup programmes (they get the company tab).
ALTER TABLE programs ADD COLUMN is_business_formation boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN programs.is_business_formation IS
  'Leads on this programme get the Business Formation tab (company records and reminders).';
UPDATE programs SET is_business_formation = true WHERE name = 'UK Business Formation';

-- Each lead gets its own programme, starting from its campaign's (editable on the lead).
ALTER TABLE leads ADD COLUMN program_id uuid REFERENCES programs(id);
COMMENT ON COLUMN leads.program_id IS 'The programme this enquiry is for; pre-filled from the campaign.';
CREATE INDEX ix_leads_program_id ON leads (program_id) WHERE program_id IS NOT NULL;
UPDATE leads l SET program_id = c.program_id
FROM campaigns c
WHERE c.id = l.campaign_id AND c.program_id IS NOT NULL AND l.program_id IS NULL;

-- One company formed for a client; a client (lead) can have several.
CREATE TABLE business_entities (
  id                     uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id        uuid NOT NULL REFERENCES organizations(id),
  lead_id                uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  contact_id             uuid REFERENCES contacts(id),
  client_name            text NOT NULL,
  company_name           text NOT NULL,
  phone_e164             text,
  email                  citext,
  residential_address    text,
  country                char(2) NOT NULL,
  city                   text NOT NULL,
  jurisdiction_type      text NOT NULL,
  jurisdiction_name      text NOT NULL,
  registration_date      date NOT NULL,
  renewal_date           date NOT NULL,
  ct_registered_by_teg   boolean NOT NULL,
  vat_registered_by_teg  boolean NOT NULL,
  ct_filing_date         date,
  vat_first_filing_date  date,
  status                 text NOT NULL DEFAULT 'active',
  liquidated_at          timestamptz,
  liquidated_by_user_id  uuid REFERENCES users(id),
  remarks                text,
  created_by_user_id     uuid REFERENCES users(id),
  deleted_at             timestamptz,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_business_entities_jurisdiction_type CHECK (jurisdiction_type IN ('mainland', 'freezone')),
  CONSTRAINT ck_business_entities_status CHECK (status IN ('active', 'liquidated')),
  CONSTRAINT ck_business_entities_country CHECK (country ~ '^[A-Z]{2}$')
);
CREATE INDEX ix_business_entities_lead_id ON business_entities (lead_id) WHERE deleted_at IS NULL;
CREATE INDEX ix_business_entities_organization_id_renewal_date
  ON business_entities (organization_id, renewal_date) WHERE deleted_at IS NULL;
CREATE TRIGGER trg_business_entities_set_updated_at
  BEFORE UPDATE ON business_entities FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE business_entities IS
  'Companies TEG formed for a client (Business Formation module); renewal, CT and VAT dates drive reminders.';

-- The Business Formation menu; each role gets the same rights it has on All Leads.
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available)
VALUES ('business_formation', NULL, 'Business Formation', '/business-formation', 'briefcase', 35, true);
INSERT INTO role_menu_permissions (role_id, menu_key, can_view, can_create, can_edit, can_delete,
                                   can_export, can_assign, data_scope)
SELECT role_id, 'business_formation', can_view, can_create, can_edit, can_delete, can_export, false, data_scope
FROM role_menu_permissions WHERE menu_key = 'leads.all';
