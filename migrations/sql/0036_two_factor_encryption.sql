-- Processing P6 (part 2): two-step sign-in for staff, encryption of passport numbers and dates of
-- birth, and Settings > Security (PR-SEC1, PR-SEC2, PR-SEC4).
--
-- Decided 13 Dec 2026: an authenticator app (TOTP) with 10 one-time recovery codes, "trust this
-- device for 30 days", a Super Admin resets a lost phone; partners have no 2FA.
-- Decided 21 Dec 2026: a week's grace period, then sign-in requires it.

-- Two-step sign-in ------------------------------------------------------------------------------
ALTER TYPE auth_event_type ADD VALUE IF NOT EXISTS 'two_factor_failed';
ALTER TYPE auth_event_type ADD VALUE IF NOT EXISTS 'two_factor_succeeded';
ALTER TYPE auth_event_type ADD VALUE IF NOT EXISTS 'two_factor_enabled';
ALTER TYPE auth_event_type ADD VALUE IF NOT EXISTS 'two_factor_reset';
ALTER TYPE auth_event_type ADD VALUE IF NOT EXISTS 'recovery_code_used';

ALTER TABLE users
  ADD COLUMN totp_secret          text,
  ADD COLUMN totp_pending_secret  text,
  ADD COLUMN totp_enabled_at      timestamptz,
  ADD COLUMN totp_last_step       bigint,
  ADD COLUMN recovery_code_hashes text[] NOT NULL DEFAULT '{}',
  ADD CONSTRAINT ck_users_totp CHECK ((totp_secret IS NULL) = (totp_enabled_at IS NULL));
COMMENT ON COLUMN users.totp_secret IS
  'Authenticator app secret, encrypted (INTEGRATIONS_SECRET_KEY). Null: two-step sign-in not set up.';
COMMENT ON COLUMN users.totp_pending_secret IS 'A secret being set up (shown as a QR code), encrypted.';
COMMENT ON COLUMN users.totp_last_step IS 'The last 30-second step used, so a code works only once.';
COMMENT ON COLUMN users.recovery_code_hashes IS 'SHA-256 of the unused one-time recovery codes.';

CREATE TABLE user_trusted_devices (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  user_id       uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  token_hash    text NOT NULL UNIQUE,
  user_agent    text,
  ip_address    inet,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz,
  expires_at    timestamptz NOT NULL
);
COMMENT ON TABLE user_trusted_devices IS
  '"Trust this device for 30 days": skips the code at sign-in (SHA-256 of the cookie only).';
CREATE INDEX ix_user_trusted_devices_user ON user_trusted_devices (user_id);

-- The grace period: staff without two-step sign-in must set it up from this moment.
UPDATE organizations
SET settings = jsonb_set(settings, '{security}',
  coalesce(settings -> 'security', '{}'::jsonb)
  || jsonb_build_object('two_factor_required_from', to_char(
       (now() + interval '7 days') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')));

-- Encryption of passport numbers and dates of birth ---------------------------------------------
-- The app encrypts them (Fernet) on write; rows written before this are encrypted by the hourly
-- processing-alerts job. passport_hash (HMAC-SHA256 of the normalised number) finds a passport
-- number without decrypting every row.
ALTER TABLE applicants
  ALTER COLUMN date_of_birth TYPE text USING to_char(date_of_birth, 'YYYY-MM-DD'),
  ADD COLUMN passport_hash text;
COMMENT ON COLUMN applicants.passport_number IS 'Encrypted (INTEGRATIONS_SECRET_KEY).';
COMMENT ON COLUMN applicants.date_of_birth IS 'Encrypted ISO date (INTEGRATIONS_SECRET_KEY).';
COMMENT ON COLUMN applicants.passport_hash IS
  'HMAC-SHA256 of the passport number (upper case, letters and digits only), for search.';
CREATE INDEX ix_applicants_passport_hash ON applicants (passport_hash)
  WHERE passport_hash IS NOT NULL;

-- Settings > Security ---------------------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('settings.security', 'settings', 'Security', '/settings/security', 'shield', 86, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, 'settings.security' FROM roles r
ON CONFLICT DO NOTHING;

-- V see who has two-step sign-in, E change the deadline and reset a user's (Super Admin).
WITH matrix (role_key, rights) AS (VALUES
  ('super_admin',   'VE'),
  ('administrator', 'V')
)
UPDATE role_menu_permissions p
SET can_view = position('V' IN m.rights) > 0,
    can_edit = position('E' IN m.rights) > 0,
    data_scope = 'all'
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = 'settings.security';
