-- =============================================================================
-- TEG CRM - notifications (revision 0008)
-- The bell is built from existing records (assignments, tasks, unassigned leads);
-- only each user's read state is stored.
-- =============================================================================

ALTER TABLE users ADD COLUMN notification_state jsonb NOT NULL DEFAULT '{}';
COMMENT ON COLUMN users.notification_state IS
  'Notification bell read state: {"read_at": <iso>, "read": [<keys opened since>]}.';

-- "Assigned to you in the last 7 days" for the bell.
CREATE INDEX ix_lead_assignments_to_user_id_created_at
  ON lead_assignments (to_user_id, created_at DESC);

-- Managers: leads waiting in Unassigned.
CREATE INDEX ix_leads_organization_id_unassigned_created_at
  ON leads (organization_id, created_at DESC) WHERE owner_user_id IS NULL AND deleted_at IS NULL;
