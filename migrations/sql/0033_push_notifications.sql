-- Phone and browser notifications for the whole bell, not only processing alerts:
-- new leads, task reminders and other notices. Each user can mute a kind.

ALTER TABLE users ADD COLUMN push_muted text[] NOT NULL DEFAULT '{}';
COMMENT ON COLUMN users.push_muted IS
  'Kinds of phone notification the user switched off: leads, tasks, processing, updates.';

CREATE TABLE push_sent (
  user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  key     text NOT NULL,
  sent_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, key)
);
COMMENT ON TABLE push_sent IS
  'Bell items already sent to a user''s phones, so each goes once. Rows older than 8 days are '
  'removed by the push job.';
CREATE INDEX ix_push_sent_sent_at ON push_sent (sent_at);
