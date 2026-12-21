-- =============================================================================
-- TEG CRM - Processing & Tracking, phase P5: money (revision 0034), 21 Dec 2026.
-- * Fee templates per programme (optionally per investment route), filled in by the
--   Super Admin in Settings > Fee Templates. A new file gets its payment schedule from them.
-- * Payments on a file: TEG professional fee, government fee, due-diligence fee,
--   investment/donation, escrow, third-party costs; refunds need Finance approval.
-- * Payment gates: a payment can be needed before the file enters a named stage
--   (Finance can override with a reason).
-- * Exchange rates to AED (the reporting currency), fetched daily, correctable by Finance.
-- * Partner commission on files, earned as TEG fee instalments are received.
-- * Finance sign-off on the file.
-- =============================================================================

-- Fee templates -------------------------------------------------------------------------------
CREATE TABLE fee_template_items (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id    uuid NOT NULL REFERENCES organizations (id),
  program_id         uuid NOT NULL REFERENCES programs (id),
  route_id           uuid REFERENCES program_routes (id),
  position           smallint NOT NULL,
  type               text NOT NULL,
  label              text NOT NULL,
  amount             numeric(14, 2) NOT NULL,
  currency           char(3) NOT NULL,
  due_days           smallint,
  before_stage       text,
  created_by_user_id uuid REFERENCES users (id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  deleted_at         timestamptz,
  CONSTRAINT ck_fee_template_items_type CHECK (type IN
    ('teg_fee', 'government_fee', 'due_diligence_fee', 'investment', 'escrow', 'third_party')),
  CONSTRAINT ck_fee_template_items_currency CHECK (currency IN
    ('AED', 'USD', 'GBP', 'EUR', 'PKR', 'CAD')),
  CONSTRAINT ck_fee_template_items_amount CHECK (amount >= 0),
  CONSTRAINT ck_fee_template_items_due_days CHECK (due_days IS NULL OR due_days BETWEEN 0 AND 3650),
  CONSTRAINT ck_fee_template_items_label CHECK (length(btrim(label)) BETWEEN 1 AND 200)
);
COMMENT ON TABLE fee_template_items IS
  'Fee template per programme: the payments a new file is given. route_id empty = every route.';
COMMENT ON COLUMN fee_template_items.due_days IS
  'Due this many days after the file is opened (empty = no due date until set on the file).';
COMMENT ON COLUMN fee_template_items.before_stage IS
  'Payment gate: must be paid before the file enters the stage with this name (or a later one).';
CREATE INDEX ix_fee_template_items_program ON fee_template_items (program_id, position)
  WHERE deleted_at IS NULL;
CREATE TRIGGER trg_fee_template_items_set_updated_at BEFORE UPDATE ON fee_template_items
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Payments on a file --------------------------------------------------------------------------
CREATE TABLE file_payments (
  id                   uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id      uuid NOT NULL REFERENCES organizations (id),
  file_id              uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  template_item_id     uuid REFERENCES fee_template_items (id),
  kind                 text NOT NULL DEFAULT 'charge',
  type                 text NOT NULL,
  label                text NOT NULL,
  amount               numeric(14, 2) NOT NULL,
  currency             char(3) NOT NULL,
  due_on               date,
  before_stage         text,
  status               text NOT NULL,
  paid_on              date,
  method               text,
  reference            text,
  notes                text,
  refund_of_id         uuid REFERENCES file_payments (id),
  reason               text,
  decided_by_user_id   uuid REFERENCES users (id),
  decided_at           timestamptz,
  decision_note        text,
  proof_status         text,
  proof_folder_id      text,
  proof_drive_file_id  text,
  proof_file_name      text,
  proof_mime_type      text,
  proof_size_bytes     bigint,
  created_by_user_id   uuid REFERENCES users (id),
  recorded_by_user_id  uuid REFERENCES users (id),
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  deleted_at           timestamptz,
  CONSTRAINT ck_file_payments_kind CHECK (kind IN ('charge', 'refund')),
  CONSTRAINT ck_file_payments_type CHECK (type IN
    ('teg_fee', 'government_fee', 'due_diligence_fee', 'investment', 'escrow', 'third_party')),
  CONSTRAINT ck_file_payments_currency CHECK (currency IN
    ('AED', 'USD', 'GBP', 'EUR', 'PKR', 'CAD')),
  CONSTRAINT ck_file_payments_amount CHECK (amount >= 0),
  CONSTRAINT ck_file_payments_status CHECK (
    (kind = 'charge' AND status IN ('due', 'paid', 'waived'))
    OR (kind = 'refund' AND status IN ('requested', 'approved', 'rejected', 'paid'))),
  CONSTRAINT ck_file_payments_paid CHECK ((status = 'paid') = (paid_on IS NOT NULL)),
  CONSTRAINT ck_file_payments_method CHECK (method IS NULL OR method IN
    ('bank_transfer', 'card', 'cash', 'cheque', 'online', 'other')),
  CONSTRAINT ck_file_payments_refund_reason CHECK (kind = 'charge' OR length(btrim(coalesce(reason, ''))) > 0),
  CONSTRAINT ck_file_payments_proof_status CHECK (proof_status IS NULL OR proof_status IN
    ('pending', 'active'))
);
COMMENT ON TABLE file_payments IS
  'Payment schedule of a processing file. kind refund = money paid back (amount positive, '
  'counted negative); refunds need approval (Finance) before they are paid.';
COMMENT ON COLUMN file_payments.status IS
  'charge: due, paid, waived. refund: requested, approved, rejected, paid.';
COMMENT ON COLUMN file_payments.reason IS 'Why a refund is given, or why a charge was waived.';
COMMENT ON COLUMN file_payments.proof_drive_file_id IS
  'Proof of payment in Google Drive, file folder / Payments (opened through the CRM).';
CREATE INDEX ix_file_payments_file ON file_payments (file_id) WHERE deleted_at IS NULL;
CREATE INDEX ix_file_payments_open ON file_payments (organization_id, status, due_on)
  WHERE deleted_at IS NULL;
CREATE TRIGGER trg_file_payments_set_updated_at BEFORE UPDATE ON file_payments
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

ALTER TABLE processing_files
  ADD COLUMN payments_folder_id text,
  ADD COLUMN finance_signed_off_at timestamptz,
  ADD COLUMN finance_signed_off_by_user_id uuid REFERENCES users (id);
COMMENT ON COLUMN processing_files.payments_folder_id IS
  'Google Drive folder <file folder> / Payments for proofs of payment.';
COMMENT ON COLUMN processing_files.finance_signed_off_at IS
  'When Finance signed the file''s money off (everything received, refunds settled).';

-- Partner commission on files (decided 21 Dec 2026, following the signed agreements) ----------
-- Each TEG professional fee instalment received earns the file's partner a commission
-- instalment from their Annex 1 rate (a percentage of that payment, or a share of a fixed
-- amount), due 15 business days later. A TEG fee refund claws back the matching share.
CREATE TABLE file_commissions (
  id                   uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id      uuid NOT NULL REFERENCES organizations (id),
  file_id              uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  partner_id           uuid NOT NULL REFERENCES partners (id),
  payment_id           uuid NOT NULL REFERENCES file_payments (id),
  annex_id             uuid REFERENCES agreement_annexes (id),
  kind                 text NOT NULL,
  rate_type            text NOT NULL,
  rate_value           numeric(12, 2) NOT NULL,
  amount               numeric(14, 2) NOT NULL,
  currency             char(3) NOT NULL,
  due_on               date NOT NULL,
  status               text NOT NULL DEFAULT 'accrued',
  approved_by_user_id  uuid REFERENCES users (id),
  approved_at          timestamptz,
  paid_on              date,
  method               text,
  reference            text,
  notes                text,
  paid_by_user_id      uuid REFERENCES users (id),
  reversed_reason      text,
  reversed_by_user_id  uuid REFERENCES users (id),
  reversed_at          timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_file_commissions_kind CHECK (kind IN ('earned', 'clawback')),
  CONSTRAINT ck_file_commissions_rate_type CHECK (rate_type IN ('percent', 'fixed')),
  CONSTRAINT ck_file_commissions_sign CHECK ((kind = 'earned') = (amount >= 0)),
  CONSTRAINT ck_file_commissions_status CHECK (status IN
    ('accrued', 'approved', 'paid', 'reversed')),
  CONSTRAINT ck_file_commissions_paid CHECK ((status = 'paid') = (paid_on IS NOT NULL)),
  CONSTRAINT ck_file_commissions_method CHECK (method IS NULL OR method IN
    ('bank_transfer', 'card', 'cash', 'cheque', 'online', 'other')),
  CONSTRAINT ck_file_commissions_reversed CHECK (status <> 'reversed'
    OR length(btrim(coalesce(reversed_reason, ''))) > 0)
);
COMMENT ON TABLE file_commissions IS
  'Partner commission on a file: one row per TEG fee payment received (earned) or TEG fee '
  'refund paid (clawback, negative). accrued -> approved -> paid (Finance), or reversed.';
COMMENT ON COLUMN file_commissions.annex_id IS
  'The Annex 1 version the rate came from (the one in force when the client was registered).';
COMMENT ON COLUMN file_commissions.paid_on IS
  'Paid to the partner (earned) or recovered from them (clawback).';
CREATE UNIQUE INDEX ux_file_commissions_payment ON file_commissions (payment_id)
  WHERE status <> 'reversed';
CREATE INDEX ix_file_commissions_file ON file_commissions (file_id);
CREATE INDEX ix_file_commissions_partner ON file_commissions (partner_id, status);
CREATE INDEX ix_file_commissions_open ON file_commissions (organization_id, status, due_on);
CREATE TRIGGER trg_file_commissions_set_updated_at BEFORE UPDATE ON file_commissions
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Exchange rates -------------------------------------------------------------------------------
CREATE TABLE fx_rates (
  day             date NOT NULL,
  currency        char(3) NOT NULL,
  aed_per_unit    numeric(18, 8) NOT NULL,
  source          text NOT NULL,
  set_by_user_id  uuid REFERENCES users (id),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (day, currency),
  CONSTRAINT ck_fx_rates_currency CHECK (currency IN ('USD', 'GBP', 'EUR', 'PKR', 'CAD')),
  CONSTRAINT ck_fx_rates_rate CHECK (aed_per_unit > 0),
  CONSTRAINT ck_fx_rates_source CHECK (source IN ('api', 'manual'))
);
COMMENT ON TABLE fx_rates IS
  'Exchange rates to AED by day. api = fetched daily; manual = set by Finance (never '
  'overwritten by the daily fetch). Payments convert at the rate on the payment date.';

-- Menus and rights ------------------------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.payments', 'processing', 'Payments', '/processing/payments', 'banknote', 41, true),
  ('settings.fee_templates', 'settings', 'Fee Templates', '/settings/fee-templates',
   'receipt', 83, true),
  ('settings.exchange_rates', 'settings', 'Exchange Rates', '/settings/exchange-rates',
   'arrow-left-right', 84, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('processing.payments'), ('settings.fee_templates'),
                   ('settings.exchange_rates')) AS m(key)
ON CONFLICT DO NOTHING;

-- processing.payments: V see amounts on files (and the Payments page), C/E add and record
-- payments, request refunds, D remove a payment, A approve refunds, override payment gates
-- and sign files off, approve and pay partner commission. Without V a user sees only the payment status of files they can open.
-- The net to TEG is shown to those with E.
WITH matrix (role_key, menu_key, rights) AS (VALUES
  ('super_admin',        'processing.payments',     'VCEDA'),
  ('administrator',      'processing.payments',     'VCEA'),
  ('finance',            'processing.payments',     'VCEDA'),
  ('head_of_processing', 'processing.payments',     'V'),
  ('case_manager',       'processing.payments',     'V'),
  ('super_admin',        'settings.fee_templates',  'VCED'),
  ('administrator',      'settings.fee_templates',  'V'),
  ('finance',            'settings.fee_templates',  'V'),
  ('head_of_processing', 'settings.fee_templates',  'V'),
  ('super_admin',        'settings.exchange_rates', 'VCED'),
  ('administrator',      'settings.exchange_rates', 'V'),
  ('finance',            'settings.exchange_rates', 'VCE')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_assign = position('A' IN m.rights) > 0,
    data_scope = 'all'
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
