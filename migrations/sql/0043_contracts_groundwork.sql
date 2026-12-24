-- =============================================================================
-- 0043 Client contracts, phase C0: groundwork (decided 23-24 Dec 2026).
-- * Contacts: postal address (only needed when a contract is issued) and the
--   parent who signs when the client is under 18.
-- * Programmes: a Visit Visa category (file numbers TEG-VIS-...) with six
--   visit visas, each starting on the general stage list.
-- * Rights: Contracts (contracts.all), Approve contracts (contracts.approve)
--   and Settings > Contracts. The Contracts screen is hidden until phase C3.
-- The TEG company and signatory are kept in organizations.settings.contracts.
-- =============================================================================

-- Contacts --------------------------------------------------------------------------------
ALTER TABLE contacts
  ADD COLUMN address               text,
  ADD COLUMN address_country       char(2),
  ADD COLUMN guardian_name         text,
  ADD COLUMN guardian_relationship text,
  ADD COLUMN guardian_email        citext,
  ADD COLUMN guardian_phone        text,
  ADD COLUMN guardian_id_number    text,
  ADD CONSTRAINT ck_contacts_guardian_relationship CHECK (
    guardian_relationship IS NULL OR guardian_relationship IN ('mother', 'father', 'legal_guardian'));
COMMENT ON COLUMN contacts.address IS 'Postal address as printed on contracts (street to postcode).';
COMMENT ON COLUMN contacts.address_country IS 'ISO 3166-1 alpha-2 country of the postal address.';
COMMENT ON COLUMN contacts.guardian_name IS 'Parent or legal guardian who signs when the client is under 18.';
COMMENT ON COLUMN contacts.guardian_id_number IS 'Parent''s passport or ID number; encrypted by the API.';

-- Visit Visa ------------------------------------------------------------------------------
ALTER TABLE programs DROP CONSTRAINT ck_programs_category;
ALTER TABLE programs ADD CONSTRAINT ck_programs_category CHECK (category IS NULL OR category IN (
  'cbi', 'rbi', 'business_visa', 'talent_visa', 'skilled', 'dnv', 'residency',
  'student', 'visit_visa', 'company', 'other'));

INSERT INTO programs (organization_id, code, name, country, is_active, offered_to_partners, category)
SELECT o.id, p.code, p.name, p.country, true, false, 'visit_visa'
FROM organizations o
CROSS JOIN (VALUES
  ('VV_SCHENGEN', 'Schengen Visit Visa',  'Schengen Area'),
  ('VV_USA',      'USA Visit Visa',       'United States'),
  ('VV_UK',       'UK Visit Visa',        'United Kingdom'),
  ('VV_CA',       'Canada Visit Visa',    'Canada'),
  ('VV_AU',       'Australia Visit Visa', 'Australia'),
  ('VV_MY',       'Malaysia Visit Visa',  'Malaysia')
) AS p(code, name, country)
ON CONFLICT (organization_id, code) DO NOTHING;

-- The general stage list, so files can open on them (a Super Admin can change it).
INSERT INTO stage_templates (organization_id, program_id, version, is_current)
SELECT p.organization_id, p.id, 1, true
FROM programs p
WHERE p.code LIKE 'VV\_%' AND p.category = 'visit_visa'
  AND NOT EXISTS (SELECT 1 FROM stage_templates t WHERE t.program_id = p.id);

INSERT INTO stage_template_stages (template_id, position, name, is_mandatory)
SELECT t.id, s.ord::smallint, s.name, true
FROM stage_templates t
JOIN programs p ON p.id = t.program_id
CROSS JOIN unnest(ARRAY['Onboarding', 'Document collection', 'Application prepared',
                        'Application filed', 'Biometrics / medicals', 'Decision', 'Visa issued',
                        'Delivered to client']) WITH ORDINALITY AS s(name, ord)
WHERE p.code LIKE 'VV\_%' AND p.category = 'visit_visa' AND t.version = 1
  AND NOT EXISTS (SELECT 1 FROM stage_template_stages x WHERE x.template_id = t.id);

-- Menus and rights ------------------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('contracts',          NULL,        'Contracts',         NULL,                  'file-signature', 35, true),
  ('contracts.all',      'contracts', 'All Contracts',     '/contracts',          'list',           35, false),
  ('contracts.approve',  'contracts', 'Approve Contracts', NULL,                  'file-check',     36, true),
  ('settings.contracts', 'settings',  'Contracts',         '/settings/contracts', 'file-signature', 87, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('contracts.all'), ('contracts.approve'), ('settings.contracts')) AS m(key)
ON CONFLICT DO NOTHING;

-- contracts.all: V see, C create and send, E work on drafts and uploads, D cancel, X export.
-- contracts.approve: V approve changed fees or terms (in scope).
-- settings.contracts: V see, E edit the company, signatory and (C1) templates.
-- Countersigning is for the signatory named in Settings > Contracts only.
WITH matrix (role_key, menu_key, rights, scope) AS (VALUES
  ('super_admin',        'contracts.all',      'VCEDX', 'all'),
  ('administrator',      'contracts.all',      'VCEDX', 'all'),
  ('head_of_sales',      'contracts.all',      'VCED',  'all'),
  ('sales_manager',      'contracts.all',      'VCED',  'subtree'),
  ('agent',              'contracts.all',      'VCE',   'own'),
  ('head_of_processing', 'contracts.all',      'VCE',   'all'),
  ('case_manager',       'contracts.all',      'V',     'own'),
  ('finance',            'contracts.all',      'VX',    'all'),
  ('compliance_officer', 'contracts.all',      'V',     'all'),
  ('super_admin',        'contracts.approve',  'V',     'all'),
  ('head_of_sales',      'contracts.approve',  'V',     'all'),
  ('sales_manager',      'contracts.approve',  'V',     'subtree'),
  ('super_admin',        'settings.contracts', 'VE',    'all'),
  ('administrator',      'settings.contracts', 'VE',    'all')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    data_scope = m.scope::data_scope
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
