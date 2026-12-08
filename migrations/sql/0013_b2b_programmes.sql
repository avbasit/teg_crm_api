-- =============================================================================
-- TEG CRM - programmes offered to B2B partners (revision 0013), decided 8 Dec 2026.
-- A programme can stay in the CRM (leads, campaigns, reports) without being offered
-- to partners: Canada Start-up Visa, Citizenship / Residency by Investment and
-- UK Innovator are withdrawn from the Partner Portal and Commission Rates only.
-- =============================================================================

ALTER TABLE programs ADD COLUMN offered_to_partners boolean NOT NULL DEFAULT true;
COMMENT ON COLUMN programs.offered_to_partners IS
  'Shown to B2B partners (application, Annex 1) and on the Commission Rates page.';

UPDATE programs SET offered_to_partners = false
WHERE code IN ('CA_SUV', 'CBI_RBI', 'UK_INNOVATOR') OR is_business_formation;

INSERT INTO programs (organization_id, code, name, country, is_active, offered_to_partners)
SELECT o.id, p.code, p.name, p.country, true, true
FROM organizations o
CROSS JOIN (VALUES
  ('VU_CBI',     'Vanuatu CBI',                          'Vanuatu'),
  ('NR_CBI',     'Nauru CBI',                            'Nauru'),
  ('ST_CBI',     'São Tomé and Príncipe CBI',            'São Tomé and Príncipe'),
  ('SL_CBI',     'Sierra Leone CBI',                     'Sierra Leone'),
  ('TR_CBI',     'Türkiye CBI',                          'Türkiye'),
  ('PT_GV',      'Portugal Golden Visa',                 'Portugal'),
  ('GR_GV',      'Greece Golden Visa',                   'Greece'),
  ('HU_GV',      'Hungary Golden Visa',                  'Hungary'),
  ('IT_GV',      'Italy Golden Visa',                    'Italy'),
  ('BR_RES',     'Brazil Residency',                     'Brazil'),
  ('AE_GV',      'UAE Golden Visa',                      'United Arab Emirates'),
  ('MT_PR',      'Malta Permanent Residency',            'Malta'),
  ('PT_D7',      'Portugal D7',                          'Portugal'),
  ('PT_D8',      'Portugal D8',                          'Portugal'),
  ('IM_STARTUP', 'Isle of Man Start Up/Innovator Visa',  'Isle of Man'),
  ('ES_DNV',     'Spain Digital Nomad Visa',             'Spain'),
  ('AU_SKILLED', 'Australia Skilled Immigration',        'Australia')
) AS p(code, name, country)
ON CONFLICT (organization_id, code) DO NOTHING;
