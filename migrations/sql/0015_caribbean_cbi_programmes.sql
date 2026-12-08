-- =============================================================================
-- TEG CRM - Caribbean CBI programmes for B2B partners (revision 0015), 8 Dec 2026.
-- Data only. The five islands are offered to partners one by one; the combined
-- "Caribbean Citizenship by Investment" stays in the CRM (leads and campaigns use
-- it) but is no longer offered to partners.
-- =============================================================================

INSERT INTO programs (organization_id, code, name, country, is_active, offered_to_partners)
SELECT o.id, p.code, p.name, p.country, true, true
FROM organizations o
CROSS JOIN (VALUES
  ('DM_CBI', 'Dominica CBI',              'Dominica'),
  ('KN_CBI', 'St. Kitts & Nevis CBI',     'St. Kitts & Nevis'),
  ('GD_CBI', 'Grenada CBI',               'Grenada'),
  ('LC_CBI', 'St. Lucia CBI',             'St. Lucia'),
  ('AG_CBI', 'Antigua & Barbuda CBI',     'Antigua & Barbuda')
) AS p(code, name, country)
ON CONFLICT (organization_id, code) DO NOTHING;

UPDATE programs SET offered_to_partners = false WHERE code = 'CARIBBEAN';
