-- =============================================================================
-- 0041 Lead follow-ups on Google Calendar (decided 22 Dec 2026).
-- Each lead follow-up becomes an event in the Super Admin's "CRM follow-ups"
-- calendar (Google Workspace, domain-wide delegation) with the assignee as a
-- guest. Settings live in organizations.settings -> 'google_calendar'.
-- A task is flagged when its event must be created, moved, re-addressed or
-- removed; the request tries straight away and the 5-minute job retries.
-- Completing a task leaves its event alone.
-- =============================================================================

ALTER TABLE tasks
  ADD COLUMN calendar_event_id    text,
  ADD COLUMN calendar_sync_needed boolean  NOT NULL DEFAULT false,
  ADD COLUMN calendar_attempts    smallint NOT NULL DEFAULT 0,
  ADD COLUMN calendar_error       text,
  ADD COLUMN calendar_synced_at   timestamptz;

COMMENT ON COLUMN tasks.calendar_event_id IS 'The Google Calendar event for this follow-up.';
COMMENT ON COLUMN tasks.calendar_sync_needed IS 'The event must be created, updated or removed.';
COMMENT ON COLUMN tasks.calendar_attempts IS 'Failed tries since the last change (retries stop at 10).';
COMMENT ON COLUMN tasks.calendar_error IS 'Why the last try failed (shown on the task).';

CREATE INDEX ix_tasks_calendar_sync ON tasks (organization_id) WHERE calendar_sync_needed;
