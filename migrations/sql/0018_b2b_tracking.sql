-- =============================================================================
-- TEG CRM - B2B Collaborator Portal, phase B3: tracking (revision 0018), 8 Dec 2026.
-- Partner milestones on partner clients, updates shared with the partner, document
-- requests, per-client email preference. Annex 1 amendments use the existing tables.
-- =============================================================================

ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_milestone_changed';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_update_shared';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_document_requested';
ALTER TYPE activity_type ADD VALUE IF NOT EXISTS 'partner_document_uploaded';

-- Only entries with this flag reach the partner's timeline (never notes, calls or names).
ALTER TABLE activities ADD COLUMN is_shared_with_partner boolean NOT NULL DEFAULT false;
CREATE INDEX ix_activities_shared_with_partner ON activities (lead_id, occurred_at DESC)
  WHERE is_shared_with_partner;

-- Partner milestones, separate from TEG's own lead statuses.
ALTER TABLE leads
  ADD COLUMN partner_milestone    text,
  ADD COLUMN partner_milestone_at timestamptz,
  ADD COLUMN partner_notify       boolean NOT NULL DEFAULT true,
  ADD CONSTRAINT ck_leads_partner_milestone CHECK (partner_milestone IS NULL OR partner_milestone IN (
    'in_communication', 'signed', 'paid', 'stage_1', 'stage_2', 'stage_3', 'stage_4', 'stage_5',
    'stage_6', 'stage_7', 'stage_8', 'approved', 'rejected', 'withdrawn', 'not_interested',
    'not_eligible', 'not_paid'));
COMMENT ON COLUMN leads.partner_notify IS 'The partner wants emails about this client.';

-- TEG asks the partner for a document about one of their clients.
CREATE TABLE partner_document_requests (
  id                    uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id       uuid NOT NULL REFERENCES organizations(id),
  partner_id            uuid NOT NULL REFERENCES partners(id) ON DELETE CASCADE,
  lead_id               uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  title                 text NOT NULL,
  note                  text,
  status                text NOT NULL DEFAULT 'open',
  document_id           uuid REFERENCES partner_documents(id),
  requested_by_user_id  uuid REFERENCES users(id),
  fulfilled_at          timestamptz,
  cancelled_at          timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_partner_document_requests_status CHECK (status IN ('open', 'fulfilled', 'cancelled'))
);
CREATE INDEX ix_partner_document_requests_lead_id ON partner_document_requests (lead_id, created_at DESC);
CREATE INDEX ix_partner_document_requests_partner_id ON partner_document_requests (partner_id, status);
CREATE TRIGGER trg_partner_document_requests_set_updated_at BEFORE UPDATE
  ON partner_document_requests FOR EACH ROW EXECUTE FUNCTION set_updated_at();
