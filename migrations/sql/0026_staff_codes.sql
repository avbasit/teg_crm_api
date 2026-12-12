-- =============================================================================
-- TEG CRM - staff codes and staff locations (revision 0026), 13 Dec 2026.
-- Every staff member gets a unique code when they are added: S + the letter of their
-- location + a number from one series shared by all locations, starting at 1001
-- (e.g. SD1001 for Head Office, Dubai). The code never changes, even if the person moves
-- location, and is never reused. SD1001 goes to the Super Admin (Abdul Basit); existing
-- staff follow in the order they joined. Locations are edited in Settings > Customizations.
-- =============================================================================

CREATE TABLE staff_locations (
  id              uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id uuid NOT NULL REFERENCES organizations (id),
  name            citext NOT NULL,
  letter          char(1) NOT NULL,
  is_active       boolean NOT NULL DEFAULT true,
  sort_order      smallint NOT NULL DEFAULT 0,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_staff_locations_name UNIQUE (organization_id, name),
  CONSTRAINT uq_staff_locations_letter UNIQUE (organization_id, letter),
  CONSTRAINT ck_staff_locations_letter CHECK (letter ~ '^[A-Z]$')
);
COMMENT ON TABLE staff_locations IS 'Where staff work. The letter goes into new staff codes (S + letter + number); changing it never changes existing codes.';
CREATE TRIGGER trg_staff_locations_updated_at BEFORE UPDATE ON staff_locations
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Every organisation starts with Head Office (Dubai, letter D).
INSERT INTO staff_locations (organization_id, name, letter, sort_order)
SELECT o.id, 'Head Office', 'D', 1 FROM organizations o;

CREATE SEQUENCE staff_code_seq START WITH 1001;

ALTER TABLE users
  ADD COLUMN staff_location_id uuid REFERENCES staff_locations (id),
  ADD COLUMN staff_code text;

UPDATE users u
SET staff_location_id = l.id
FROM staff_locations l
WHERE l.organization_id = u.organization_id;

-- Existing staff: the Super Admin Abdul Basit first, then in the order they joined.
WITH ordered AS (
  SELECT u.id,
         row_number() OVER (
           ORDER BY (r.key = 'super_admin' AND lower(trim(u.full_name)) = 'abdul basit') DESC,
                    u.created_at, u.id
         ) AS n
  FROM users u
  JOIN roles r ON r.id = u.role_id
)
UPDATE users u
SET staff_code = 'SD' || (1000 + o.n)
FROM ordered o
WHERE o.id = u.id;

SELECT setval('staff_code_seq', 1001 + (SELECT count(*) FROM users), false);

-- New staff get their code as they are added (from the API, imports or anything else).
CREATE FUNCTION assign_staff_code() RETURNS trigger AS $$
BEGIN
  IF NEW.staff_code IS NULL THEN
    NEW.staff_code := 'S'
      || COALESCE((SELECT letter FROM staff_locations WHERE id = NEW.staff_location_id), 'X')
      || nextval('staff_code_seq');
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_users_staff_code BEFORE INSERT ON users
  FOR EACH ROW EXECUTE FUNCTION assign_staff_code();

-- Codes never change once given.
CREATE FUNCTION keep_staff_code() RETURNS trigger AS $$
BEGIN
  IF OLD.staff_code IS NOT NULL AND NEW.staff_code IS DISTINCT FROM OLD.staff_code THEN
    RAISE EXCEPTION 'A staff code never changes';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_users_keep_staff_code BEFORE UPDATE OF staff_code ON users
  FOR EACH ROW EXECUTE FUNCTION keep_staff_code();

ALTER TABLE users ALTER COLUMN staff_code SET NOT NULL;
CREATE UNIQUE INDEX uq_users_staff_code ON users (staff_code);
COMMENT ON COLUMN users.staff_code IS 'S + location letter + number (shared series from 1001). Given on creation; never changes or is reused.';
