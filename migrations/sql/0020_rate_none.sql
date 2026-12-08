-- =============================================================================
-- TEG CRM - "No commission" separate from "To be agreed" (revision 0020), 9 Dec 2026.
-- rate_type: percent | fixed | none (no commission / no fee) | tba (to be agreed;
-- used when a partner's own rate overrides a standard one with "to be agreed").
-- =============================================================================

ALTER TABLE commission_rates DROP CONSTRAINT ck_commission_rates_rate_type;
ALTER TABLE commission_rates ADD CONSTRAINT ck_commission_rates_rate_type
  CHECK (rate_type IN ('percent', 'fixed', 'none', 'tba'));
ALTER TABLE commission_rates DROP CONSTRAINT ck_commission_rates_fixed_has_currency;
ALTER TABLE commission_rates ADD CONSTRAINT ck_commission_rates_fixed_has_currency
  CHECK (rate_type <> 'fixed' OR currency IS NOT NULL);
