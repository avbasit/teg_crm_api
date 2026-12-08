-- =============================================================================
-- TEG CRM - ending a partnership with 30 days' notice (revision 0017), 8 Dec 2026.
-- Only a Super Admin terminates. The partner is emailed the notice; client
-- registration stops at once; unsigned agreements are closed; the Super Admin
-- chooses whether the partner's clients stay credited or go back to TEG.
-- =============================================================================

ALTER TABLE partners
  ADD COLUMN termination_notice_at    timestamptz,
  ADD COLUMN termination_effective_at timestamptz,
  ADD COLUMN terminated_by_user_id    uuid REFERENCES users(id),
  ADD COLUMN termination_clients      text,
  ADD CONSTRAINT ck_partners_termination_clients
    CHECK (termination_clients IS NULL OR termination_clients IN ('keep', 'release'));
COMMENT ON COLUMN partners.termination_effective_at IS
  'End of the 30-day notice period (Section 9 of the agreements).';

ALTER TABLE partner_agreements DROP CONSTRAINT ck_partner_agreements_status;
ALTER TABLE partner_agreements ADD CONSTRAINT ck_partner_agreements_status
  CHECK (status IN ('pending_signature', 'under_review', 'changes_requested', 'approved',
                    'active', 'rejected', 'superseded', 'terminated'));

ALTER TABLE agreement_annexes DROP CONSTRAINT ck_agreement_annexes_status;
ALTER TABLE agreement_annexes ADD CONSTRAINT ck_agreement_annexes_status
  CHECK (status IN ('pending_signature', 'under_review', 'changes_requested', 'approved',
                    'active', 'rejected', 'superseded', 'terminated'));
