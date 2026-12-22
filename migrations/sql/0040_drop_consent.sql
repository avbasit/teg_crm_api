-- =============================================================================
-- 0040 No consent form in the CRM (decided 22 Dec 2026).
-- Consent is part of the agreement the client signs, so it isn't recorded a
-- second time. Removes the Settings > Consent Form menu, the consent form
-- versions and the consent fields on client contacts. Past audit entries and
-- file timeline notes about consent are kept.
-- =============================================================================

DELETE FROM role_menu_permissions WHERE menu_key = 'settings.consent';
DELETE FROM app_menus WHERE key = 'settings.consent';

DROP TABLE consent_forms;

ALTER TABLE contacts
  DROP CONSTRAINT ck_contacts_consent,
  DROP CONSTRAINT ck_contacts_consent_method,
  DROP COLUMN consent_on,
  DROP COLUMN consent_version,
  DROP COLUMN consent_method,
  DROP COLUMN consent_notes,
  DROP COLUMN consent_by_user_id,
  DROP COLUMN consent_recorded_at;
