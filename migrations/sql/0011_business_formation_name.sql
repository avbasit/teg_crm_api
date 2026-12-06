-- =============================================================================
-- TEG CRM - Business Formation programme name (revision 0011)
-- "UK Business Formation" becomes "Business Formation": companies are formed in the
-- UK, the UAE and elsewhere (user request, 6 Dec 2026).
-- =============================================================================

UPDATE programs
SET name = 'Business Formation', code = 'BUSINESS_FORMATION', country = NULL
WHERE code = 'UK_BUSINESS'
  AND NOT EXISTS (
    SELECT 1 FROM programs other
    WHERE other.organization_id = programs.organization_id AND other.code = 'BUSINESS_FORMATION'
  );
