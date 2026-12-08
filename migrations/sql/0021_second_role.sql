-- =============================================================================
-- TEG CRM - a second role per user (revision 0021), 9 Dec 2026.
-- E.g. an Agent who is also a Partnerships Manager. The user gets the rights of
-- both roles combined; on each menu the wider data scope applies. Super Admin
-- can't be a second role.
-- =============================================================================

ALTER TABLE users
  ADD COLUMN second_role_id uuid REFERENCES roles (id),
  ADD CONSTRAINT ck_users_second_role_differs CHECK (second_role_id IS NULL OR second_role_id <> role_id);

CREATE INDEX ix_users_second_role ON users (second_role_id) WHERE second_role_id IS NOT NULL;
