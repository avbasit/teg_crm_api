-- =============================================================================
-- TEG CRM - document checklists in Partner Marketing Material (revision 0027), 15 Dec 2026.
-- Each programme gets a third kind of partner material, "Document checklist", beside
-- flyers and process flows (Drive folder Marketing Material/<programme>/Document checklist).
-- =============================================================================

ALTER TABLE marketing_materials DROP CONSTRAINT marketing_materials_kind_check;
ALTER TABLE marketing_materials ADD CONSTRAINT marketing_materials_kind_check
  CHECK (kind IN ('flyer', 'process_flow', 'document_checklist'));
