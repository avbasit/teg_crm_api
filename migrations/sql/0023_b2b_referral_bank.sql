-- =============================================================================
-- TEG CRM - partner referral codes and bank details (revision 0023), 10 Dec 2026.
-- * Referral code (e.g. ABC01): issued when a partner is approved. A client who contacts
--   TEG directly and quotes it is credited to that partner (staff enter it on the lead,
--   or it arrives in a "Referral code" question on a website / lead form).
-- * Bank details: the partner enters them once after activation; afterwards only a
--   Super Admin can change them.
-- =============================================================================

ALTER TABLE partners
  ADD COLUMN referral_code citext,
  ADD COLUMN bank_details jsonb,
  ADD COLUMN bank_details_at timestamptz,
  ADD COLUMN bank_details_by_partner_user_id uuid REFERENCES partner_users (id) ON DELETE SET NULL,
  ADD COLUMN bank_details_by_user_id uuid REFERENCES users (id);
CREATE UNIQUE INDEX uq_partners_referral_code ON partners (organization_id, referral_code)
  WHERE referral_code IS NOT NULL;

-- What the client quoted (kept even when it matched no partner).
ALTER TABLE leads ADD COLUMN referral_code text;

-- How the client reached the partner's list: registered by the partner, or by referral code.
ALTER TABLE partner_client_registrations
  ADD COLUMN via text NOT NULL DEFAULT 'partner',
  ADD CONSTRAINT ck_partner_client_registrations_via CHECK (via IN ('partner', 'referral_code'));

-- Codes for partners already approved: first 3 letters of the name + a running number.
WITH base AS (
  SELECT id, organization_id, created_at,
         rpad(left(regexp_replace(upper(coalesce(legal_name, '')), '[^A-Z]', '', 'g'), 3), 3, 'X') AS prefix
  FROM partners
  WHERE referral_code IS NULL AND status IN ('approved', 'active', 'suspended', 'terminated')
), numbered AS (
  SELECT id, prefix || lpad(row_number() OVER (PARTITION BY organization_id, prefix ORDER BY created_at)::text, 2, '0') AS code
  FROM base
)
UPDATE partners p SET referral_code = n.code FROM numbered n WHERE p.id = n.id;
