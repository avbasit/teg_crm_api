-- Processing P6 (part 1): KYC/AML records per applicant, KYC evidence, the compliance gate
-- before Submitted, consent forms and client consent (PR-K1 - PR-K4, PR-DP2).
--
-- "compliance" already names Business Formation reminders, so the tables are kyc_*.

-- KYC record: one per applicant ------------------------------------------------------------------
-- open (being filled) -> review (with the Compliance Officer) -> approved, or returned to fix.
-- A high-risk record approved by the Compliance Officer goes to director (Super Admin) first.
-- Screening is done outside the CRM; each check is clear, a match, or skipped (with a reason).
CREATE TABLE kyc_records (
  id                    uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id       uuid NOT NULL REFERENCES organizations (id),
  file_id               uuid NOT NULL REFERENCES processing_files (id) ON DELETE CASCADE,
  applicant_id          uuid NOT NULL REFERENCES applicants (id) ON DELETE CASCADE,
  pep                   text,
  pep_notes             text,
  sanctions             text,
  sanctions_notes       text,
  adverse_media         text,
  adverse_media_notes   text,
  screened_with         text,
  source_of_funds       text,
  source_of_wealth      text,
  risk_rating           text,
  risk_notes            text,
  checked_by_user_id    uuid REFERENCES users (id),
  checked_on            date,
  status                text NOT NULL DEFAULT 'open',
  submitted_by_user_id  uuid REFERENCES users (id),
  submitted_at          timestamptz,
  approved_by_user_id   uuid REFERENCES users (id),
  approved_at           timestamptz,
  director_by_user_id   uuid REFERENCES users (id),
  director_at           timestamptz,
  returned_reason       text,
  returned_by_user_id   uuid REFERENCES users (id),
  returned_at           timestamptz,
  drive_folder_id       text,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_kyc_records_applicant UNIQUE (applicant_id),
  CONSTRAINT ck_kyc_records_pep CHECK (pep IS NULL OR pep IN ('clear', 'match', 'skipped')),
  CONSTRAINT ck_kyc_records_sanctions CHECK (sanctions IS NULL
    OR sanctions IN ('clear', 'match', 'skipped')),
  CONSTRAINT ck_kyc_records_adverse_media CHECK (adverse_media IS NULL
    OR adverse_media IN ('clear', 'match', 'skipped')),
  CONSTRAINT ck_kyc_records_risk CHECK (risk_rating IS NULL
    OR risk_rating IN ('low', 'medium', 'high')),
  CONSTRAINT ck_kyc_records_status CHECK (status IN
    ('open', 'review', 'director', 'approved', 'returned')),
  CONSTRAINT ck_kyc_records_approved CHECK (status NOT IN ('director', 'approved')
    OR approved_by_user_id IS NOT NULL),
  CONSTRAINT ck_kyc_records_director CHECK (status <> 'approved' OR risk_rating <> 'high'
    OR director_by_user_id IS NOT NULL),
  CONSTRAINT ck_kyc_records_returned CHECK (status <> 'returned'
    OR length(btrim(coalesce(returned_reason, ''))) > 0)
);
COMMENT ON TABLE kyc_records IS
  'KYC/AML record per applicant (PR-K1): PEP, sanctions, adverse media (checked outside the '
  'CRM: clear, match or skipped), source of funds and wealth, risk rating. '
  'open -> review -> approved (Compliance Officer); high risk also needs a Super Admin '
  '(director). Editing an approved record sends it back to open.';
COMMENT ON COLUMN kyc_records.screened_with IS
  'Where the checks were run, e.g. World-Check, Dow Jones, Google search.';
COMMENT ON COLUMN kyc_records.drive_folder_id IS 'Google Drive folder of the evidence uploads.';
CREATE INDEX ix_kyc_records_file ON kyc_records (file_id);
CREATE INDEX ix_kyc_records_status ON kyc_records (organization_id, status);
CREATE TRIGGER trg_kyc_records_set_updated_at BEFORE UPDATE ON kyc_records
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE kyc_evidence (
  id                   uuid PRIMARY KEY DEFAULT uuidv7(),
  record_id            uuid NOT NULL REFERENCES kyc_records (id) ON DELETE CASCADE,
  status               text NOT NULL DEFAULT 'pending',
  drive_folder_id      text NOT NULL,
  drive_file_id        text,
  file_name            text NOT NULL,
  mime_type            text NOT NULL,
  size_bytes           bigint NOT NULL,
  md5                  text,
  uploaded_by_user_id  uuid REFERENCES users (id),
  uploaded_at          timestamptz NOT NULL DEFAULT now(),
  deleted_at           timestamptz,
  CONSTRAINT ck_kyc_evidence_status CHECK (status IN ('pending', 'active')),
  CONSTRAINT ck_kyc_evidence_size CHECK (size_bytes > 0)
);
COMMENT ON TABLE kyc_evidence IS
  'Screenshots and reports behind a KYC record (the files are in Google Drive).';
CREATE INDEX ix_kyc_evidence_record ON kyc_evidence (record_id);

-- Consent forms and client consent (PR-DP2) ------------------------------------------------------
CREATE TABLE consent_forms (
  id                      uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id         uuid NOT NULL REFERENCES organizations (id),
  version                 smallint NOT NULL,
  title                   text NOT NULL,
  body                    text NOT NULL,
  published_at            timestamptz,
  published_by_user_id    uuid REFERENCES users (id),
  created_by_user_id      uuid REFERENCES users (id),
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_consent_forms_version UNIQUE (organization_id, version),
  CONSTRAINT ck_consent_forms_version CHECK (version > 0)
);
COMMENT ON TABLE consent_forms IS
  'Versions of the client consent form. A draft (published_at null) can be edited and '
  'printed; consent is recorded only against a published version, which is then fixed.';
CREATE TRIGGER trg_consent_forms_set_updated_at BEFORE UPDATE ON consent_forms
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

ALTER TABLE contacts
  ADD COLUMN consent_on date,
  ADD COLUMN consent_version smallint,
  ADD COLUMN consent_method text,
  ADD COLUMN consent_notes text,
  ADD COLUMN consent_by_user_id uuid REFERENCES users (id),
  ADD COLUMN consent_recorded_at timestamptz,
  ADD CONSTRAINT ck_contacts_consent CHECK ((consent_on IS NULL) = (consent_version IS NULL)
    AND (consent_on IS NULL) = (consent_method IS NULL)),
  ADD CONSTRAINT ck_contacts_consent_method CHECK (consent_method IS NULL
    OR consent_method IN ('signed_form', 'email', 'portal', 'other'));
COMMENT ON COLUMN contacts.consent_on IS
  'When the client consented to their data being processed and shared with authorities.';
COMMENT ON COLUMN contacts.consent_version IS 'The consent form version they agreed to.';

INSERT INTO consent_forms (organization_id, version, title, body)
SELECT o.id, 1, 'Consent to process and share personal data', $consent$This form explains what we do with your personal data, and the data of family members included in your application, when we handle your immigration, residency or citizenship application. Please read it, ask us about anything that is unclear, and sign at the end.

1. What we collect
Your name, contact details, date and place of birth, nationality, passport and identity documents, photographs, family and marital details, education and work history, financial information (including bank statements, source of funds and source of wealth), police and medical certificates, and anything else a programme or authority asks for. We collect the same for each family member included in your application.

2. Why we use it
- To assess your eligibility, prepare your application and submit it on your behalf.
- To carry out the identity, anti-money-laundering and due diligence checks the law and the programmes require of us. These include checks for politically exposed persons (PEP), sanctions screening and adverse media searches.
- To keep you informed about your application and to collect our fees.
- To meet our legal, regulatory and record-keeping obligations.

3. Who we share it with
We share your data only as far as your application needs it, with:
- government authorities and their appointed units, such as citizenship-by-investment units, immigration and residency departments, embassies and consulates;
- licensed due diligence firms appointed by those authorities;
- banks, escrow agents, developers and other parties that receive your investment or payment;
- translators, notaries and couriers working on your documents;
- the referral partner who introduced you to us, who sees the progress of your application but not your documents or financial details;
- our professional advisers and, where the law requires it, regulators and law enforcement.

4. Transfers abroad
Your application will usually be handled by more than one TEG office and sent to authorities in other countries, including countries outside the UK, the UAE, Canada and Pakistan. Some of these countries may not protect personal data to the same standard as your own. By signing, you agree to these transfers. Where we can, we use contracts or other safeguards to protect your data.

5. How long we keep it
We keep your file for 6 years after it closes because anti-money-laundering rules require it. After that it is reviewed and then deleted or anonymised, unless the law requires us to keep it longer.

6. How we protect it
Your data is kept in TEG's secure client system and document storage. Access is limited to the staff who work on your file, every access is logged, and identity numbers are stored encrypted.

7. Your rights
You may ask us to show you the data we hold about you, correct it, delete it, limit how we use it, or give you a copy to take elsewhere. You may also complain to your data protection authority (in the UK, the Information Commissioner's Office). Some rights are limited while an application is in progress or while the law requires us to keep records.

8. Withdrawing your consent
You may withdraw this consent at any time by writing to us. Withdrawing does not affect anything we did before you withdrew. However, we may then be unable to continue your application, and the law may still require us to keep some records.

9. Family members
If you sign for family members (including children under 18), you confirm that you are entitled to do so and that you have told them how their data will be used.

10. Your consent
I have read this form. I agree that TEG may collect, use, transfer and share my personal data, and that of the family members listed below, as described above.$consent$
FROM organizations o;

-- Menus and rights ------------------------------------------------------------------------------
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('processing.kyc', 'processing', 'Compliance', '/processing/compliance', 'shield-check', 42,
   true),
  ('settings.consent', 'settings', 'Consent Form', '/settings/consent', 'file-signature', 85,
   true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('processing.kyc'), ('settings.consent')) AS m(key)
ON CONFLICT DO NOTHING;

-- processing.kyc: V see KYC records (the KYC tab and the Compliance page), C/E record checks,
-- upload evidence, send for approval, put a file on compliance hold or release it,
-- A approve or return records (the Compliance Officer), X export the compliance pack.
-- High-risk records also need a Super Admin's approval (D1: Director = Super Admin).
-- settings.consent: V read the consent form versions, C/E write and publish a new version.
WITH matrix (role_key, menu_key, rights) AS (VALUES
  ('super_admin',        'processing.kyc',   'VCEDXA'),
  ('administrator',      'processing.kyc',   'VX'),
  ('compliance_officer', 'processing.kyc',   'VCEXA'),
  ('head_of_processing', 'processing.kyc',   'VCE'),
  ('case_manager',       'processing.kyc',   'VCE'),
  ('super_admin',        'settings.consent', 'VCED'),
  ('administrator',      'settings.consent', 'V'),
  ('compliance_officer', 'settings.consent', 'V'),
  ('head_of_processing', 'settings.consent', 'V')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    can_assign = position('A' IN m.rights) > 0,
    data_scope = 'all'
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;
