-- =============================================================================
-- TEG CRM - two rates per programme and engagement (revision 0019), 8 Dec 2026:
-- Commission, and Professional Fee / Processing Fee. Each can be a percentage, a
-- fixed amount or "to be agreed". Existing rates are commissions.
-- =============================================================================

ALTER TABLE commission_rates
  ADD COLUMN component text NOT NULL DEFAULT 'commission',
  ADD CONSTRAINT ck_commission_rates_component CHECK (component IN ('commission', 'professional_fee'));

DROP INDEX uq_commission_rates_standard;
DROP INDEX uq_commission_rates_partner;
CREATE UNIQUE INDEX uq_commission_rates_standard
  ON commission_rates (organization_id, program_id, engagement_type, component)
  WHERE partner_id IS NULL AND is_active;
CREATE UNIQUE INDEX uq_commission_rates_partner
  ON commission_rates (partner_id, program_id, engagement_type, component)
  WHERE partner_id IS NOT NULL AND is_active;

-- Annex 1 rows carry both, frozen at generation.
ALTER TABLE agreement_commissions
  ADD COLUMN fee_rate_type  text,
  ADD COLUMN fee_rate_value numeric(12, 2),
  ADD COLUMN fee_currency   char(3),
  ADD COLUMN fee_notes      text;
