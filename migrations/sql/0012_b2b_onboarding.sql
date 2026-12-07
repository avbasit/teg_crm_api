-- =============================================================================
-- TEG CRM - B2B Collaborator Portal, phase B1: partner onboarding (revision 0012)
-- Requirements: docs/B2B Section (19 Nov 2026); decisions 7 Dec 2026.
-- Partners are a separate account type: their own logins, sessions and tokens.
-- =============================================================================

CREATE SEQUENCE partner_code_seq;
CREATE SEQUENCE partner_agreement_ref_seq;

-- One collaborator: a company or an individual.
CREATE TABLE partners (
  id                    uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id       uuid NOT NULL REFERENCES organizations(id),
  code                  text NOT NULL,
  partner_type          text,
  legal_name            text,
  signatory_name        text,
  contact_person_name   text,
  contact_phone_e164    text,
  contact_email         citext,
  address               jsonb NOT NULL DEFAULT '{}',
  status                text NOT NULL DEFAULT 'draft',
  status_reason         text,
  drive_folder_id       text,
  drive_subfolders      jsonb NOT NULL DEFAULT '{}',
  declaration_at        timestamptz,
  submitted_at          timestamptz,
  approved_by_user_id   uuid REFERENCES users(id),
  approved_at           timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partners_organization_id_code UNIQUE (organization_id, code),
  CONSTRAINT ck_partners_partner_type CHECK (partner_type IS NULL OR partner_type IN ('company', 'individual')),
  CONSTRAINT ck_partners_status CHECK (status IN ('draft', 'pending_signature', 'under_review',
    'changes_requested', 'active', 'suspended', 'rejected', 'terminated'))
);
CREATE INDEX ix_partners_organization_id_status ON partners (organization_id, status);
COMMENT ON TABLE partners IS 'B2B collaborators (company or individual); onboarding status drives portal access.';

-- The one portal login per partner (kept apart from staff users).
CREATE TABLE partner_users (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations(id),
  partner_id          uuid NOT NULL REFERENCES partners(id) ON DELETE CASCADE,
  email               citext NOT NULL,
  password_hash       text NOT NULL,
  status              text NOT NULL DEFAULT 'pending_verification',
  email_verified_at   timestamptz,
  last_login_at       timestamptz,
  failed_login_count  smallint NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  signup_ip           inet,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partner_users_partner_id UNIQUE (partner_id),
  CONSTRAINT uq_partner_users_email UNIQUE (email),
  CONSTRAINT ck_partner_users_status CHECK (status IN ('pending_verification', 'active', 'disabled'))
);

CREATE TABLE partner_sessions (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  partner_user_id  uuid NOT NULL REFERENCES partner_users(id) ON DELETE CASCADE,
  token_hash       text NOT NULL,
  user_agent       text,
  ip_address       inet,
  expires_at       timestamptz NOT NULL,
  revoked_at       timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partner_sessions_token_hash UNIQUE (token_hash)
);
CREATE INDEX ix_partner_sessions_partner_user_id ON partner_sessions (partner_user_id);

-- One-time links: email verification and password reset (hash only).
CREATE TABLE partner_tokens (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  partner_user_id  uuid NOT NULL REFERENCES partner_users(id) ON DELETE CASCADE,
  purpose          text NOT NULL,
  token_hash       text NOT NULL,
  expires_at       timestamptz NOT NULL,
  used_at          timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partner_tokens_token_hash UNIQUE (token_hash),
  CONSTRAINT ck_partner_tokens_purpose CHECK (purpose IN ('verify_email', 'reset_password'))
);
CREATE INDEX ix_partner_tokens_partner_user_id ON partner_tokens (partner_user_id, purpose);

-- Each engagement type a partner holds (one or both), each with its own agreement.
CREATE TABLE partner_engagements (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id  uuid NOT NULL REFERENCES organizations(id),
  partner_id       uuid NOT NULL REFERENCES partners(id) ON DELETE CASCADE,
  engagement_type  text NOT NULL,
  status           text NOT NULL DEFAULT 'draft',
  activated_at     timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partner_engagements_partner_id_engagement_type UNIQUE (partner_id, engagement_type),
  CONSTRAINT ck_partner_engagements_engagement_type CHECK (engagement_type IN ('b2b_collaborator', 'submission_agent')),
  CONSTRAINT ck_partner_engagements_status CHECK (status IN ('draft', 'pending_signature', 'under_review',
    'changes_requested', 'approved', 'active', 'rejected', 'terminated'))
);

CREATE TABLE partner_engagement_programs (
  engagement_id     uuid NOT NULL REFERENCES partner_engagements(id) ON DELETE CASCADE,
  program_id        uuid NOT NULL REFERENCES programs(id),
  added_by_annex_id uuid,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (engagement_id, program_id)
);

-- The two versioned templates; clauses tagged always / company / individual.
CREATE TABLE agreement_templates (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations(id),
  engagement_type     text NOT NULL,
  version             integer NOT NULL,
  title               text NOT NULL,
  clauses             jsonb NOT NULL DEFAULT '[]',
  is_active           boolean NOT NULL DEFAULT true,
  created_by_user_id  uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_agreement_templates_org_type_version UNIQUE (organization_id, engagement_type, version),
  CONSTRAINT ck_agreement_templates_engagement_type CHECK (engagement_type IN ('b2b_collaborator', 'submission_agent'))
);

-- Every file filed to Google Drive (KYC, agreements, later client documents).
CREATE TABLE partner_documents (
  id                           uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id              uuid NOT NULL REFERENCES organizations(id),
  partner_id                   uuid NOT NULL REFERENCES partners(id) ON DELETE CASCADE,
  lead_id                      uuid REFERENCES leads(id),
  kind                         text NOT NULL,
  drive_file_id                text,
  file_name                    text NOT NULL,
  mime_type                    text NOT NULL,
  size_bytes                   bigint,
  sha256                       text,
  status                       text NOT NULL DEFAULT 'pending',
  uploaded_by_partner_user_id  uuid REFERENCES partner_users(id),
  uploaded_by_user_id          uuid REFERENCES users(id),
  replaced_at                  timestamptz,
  created_at                   timestamptz NOT NULL DEFAULT now(),
  updated_at                   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_partner_documents_kind CHECK (kind IN ('trade_licence', 'signatory_id', 'id_passport',
    'agreement_generated', 'agreement_signed', 'agreement_countersigned',
    'annex_generated', 'annex_signed', 'annex_countersigned', 'client_document')),
  CONSTRAINT ck_partner_documents_status CHECK (status IN ('pending', 'stored', 'failed'))
);
CREATE INDEX ix_partner_documents_partner_id ON partner_documents (partner_id, kind);

-- Each generated agreement (one per engagement; a new version if details change).
CREATE TABLE partner_agreements (
  id                        uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id           uuid NOT NULL REFERENCES organizations(id),
  engagement_id             uuid NOT NULL REFERENCES partner_engagements(id) ON DELETE CASCADE,
  template_id               uuid NOT NULL REFERENCES agreement_templates(id),
  reference                 text NOT NULL,
  version                   integer NOT NULL DEFAULT 1,
  generated_doc_id          uuid REFERENCES partner_documents(id),
  signed_doc_id             uuid REFERENCES partner_documents(id),
  countersigned_doc_id      uuid REFERENCES partner_documents(id),
  countersigned_by_user_id  uuid REFERENCES users(id),
  reviewed_by_user_id       uuid REFERENCES users(id),
  reviewed_at               timestamptz,
  review_note               text,
  sha256                    text,
  status                    text NOT NULL DEFAULT 'pending_signature',
  superseded_at             timestamptz,
  created_at                timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_partner_agreements_reference_version UNIQUE (organization_id, reference, version),
  CONSTRAINT ck_partner_agreements_status CHECK (status IN ('pending_signature', 'under_review',
    'changes_requested', 'approved', 'active', 'rejected', 'superseded'))
);
CREATE INDEX ix_partner_agreements_engagement_id ON partner_agreements (engagement_id);
CREATE INDEX ix_partner_agreements_status ON partner_agreements (organization_id, status);

-- Annex 1 (commissions) and later amendments.
CREATE TABLE agreement_annexes (
  id                    uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id       uuid NOT NULL REFERENCES organizations(id),
  agreement_id          uuid NOT NULL REFERENCES partner_agreements(id) ON DELETE CASCADE,
  version               integer NOT NULL DEFAULT 1,
  reason                text NOT NULL DEFAULT 'original',
  generated_doc_id      uuid REFERENCES partner_documents(id),
  signed_doc_id         uuid REFERENCES partner_documents(id),
  countersigned_doc_id  uuid REFERENCES partner_documents(id),
  status                text NOT NULL DEFAULT 'pending_signature',
  effective_from        timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_agreement_annexes_agreement_id_version UNIQUE (agreement_id, version),
  CONSTRAINT ck_agreement_annexes_reason CHECK (reason IN ('original', 'programmes_added', 'rate_changed')),
  CONSTRAINT ck_agreement_annexes_status CHECK (status IN ('pending_signature', 'under_review',
    'changes_requested', 'approved', 'active', 'rejected', 'superseded'))
);

-- Standard rates (partner_id NULL) and rates changed for one partner.
CREATE TABLE commission_rates (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  organization_id     uuid NOT NULL REFERENCES organizations(id),
  partner_id          uuid REFERENCES partners(id) ON DELETE CASCADE,
  program_id          uuid NOT NULL REFERENCES programs(id),
  engagement_type     text NOT NULL,
  rate_type           text NOT NULL,
  rate_value          numeric(12, 2) NOT NULL,
  currency            char(3),
  notes               text,
  is_active           boolean NOT NULL DEFAULT true,
  changed_by_user_id  uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_commission_rates_engagement_type CHECK (engagement_type IN ('b2b_collaborator', 'submission_agent')),
  CONSTRAINT ck_commission_rates_rate_type CHECK (rate_type IN ('percent', 'fixed')),
  CONSTRAINT ck_commission_rates_fixed_has_currency CHECK (rate_type = 'percent' OR currency IS NOT NULL)
);
CREATE UNIQUE INDEX uq_commission_rates_standard
  ON commission_rates (organization_id, program_id, engagement_type) WHERE partner_id IS NULL AND is_active;
CREATE UNIQUE INDEX uq_commission_rates_partner
  ON commission_rates (partner_id, program_id, engagement_type) WHERE partner_id IS NOT NULL AND is_active;

-- The commission rows copied into each annex version (never change afterwards).
CREATE TABLE agreement_commissions (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  annex_id      uuid NOT NULL REFERENCES agreement_annexes(id) ON DELETE CASCADE,
  program_id    uuid NOT NULL REFERENCES programs(id),
  program_name  text NOT NULL,
  rate_type     text,
  rate_value    numeric(12, 2),
  currency      char(3),
  notes         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_agreement_commissions_annex_id ON agreement_commissions (annex_id);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['partners', 'partner_users', 'partner_sessions', 'partner_tokens',
    'partner_engagements', 'partner_engagement_programs', 'agreement_templates', 'partner_documents',
    'partner_agreements', 'agreement_annexes', 'commission_rates', 'agreement_commissions']
  LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION set_updated_at()',
                   'trg_' || t || '_set_updated_at', t);
  END LOOP;
END $$;

-- B2B settings (organization.settings.b2b); the Drive folder comes from Vercel (B2B_DRIVE_ROOT_FOLDER_ID).
UPDATE organizations
SET settings = settings || '{"b2b": {"protection_months": 12, "max_file_mb": 10}}'::jsonb
WHERE NOT (settings ? 'b2b');

-- Partnerships Manager: a new staff role. CRM rights equal to Agent (decision 7 Dec 2026),
-- plus the B2B pages below.
INSERT INTO roles (organization_id, key, name, description, hierarchy_level, data_scope, is_system)
SELECT o.id, 'partnerships_manager', 'Partnerships Manager',
       'Owns the B2B channel: reviews partner applications, countersigns agreements, manages partners. Otherwise works like an Agent.',
       20, 'own', true
FROM organizations o
WHERE NOT EXISTS (SELECT 1 FROM roles r WHERE r.organization_id = o.id AND r.key = 'partnerships_manager');

INSERT INTO role_menu_permissions (role_id, menu_key, can_view, can_create, can_edit, can_delete,
                                   can_export, can_assign, data_scope)
SELECT pm.id, p.menu_key, p.can_view, p.can_create, p.can_edit, p.can_delete, p.can_export,
       p.can_assign, p.data_scope
FROM roles pm
JOIN roles agent ON agent.organization_id = pm.organization_id AND agent.key = 'agent'
JOIN role_menu_permissions p ON p.role_id = agent.id
WHERE pm.key = 'partnerships_manager'
ON CONFLICT DO NOTHING;

-- B2B menus (B2B Partners group, and three settings pages).
INSERT INTO app_menus (key, parent_key, label, route, icon, sort_order, is_available) VALUES
  ('b2b',                       NULL,       'B2B Partners',        NULL,                       'handshake', 45, true),
  ('b2b.applications',          'b2b',      'Applications',        '/b2b/applications',        'inbox',     46, true),
  ('b2b.partners',              'b2b',      'Partners',            '/b2b/partners',            'users',     47, true),
  ('settings.b2b_templates',    'settings', 'Agreement Templates', '/settings/b2b-templates',  'file-text', 77, true),
  ('settings.b2b_commissions',  'settings', 'Commission Rates',    '/settings/b2b-commissions','percent',   78, true),
  ('settings.b2b',              'settings', 'B2B Settings',        '/settings/b2b',            'handshake', 79, true);

INSERT INTO role_menu_permissions (role_id, menu_key)
SELECT r.id, m.key FROM roles r
CROSS JOIN (VALUES ('b2b.applications'), ('b2b.partners'), ('settings.b2b_templates'),
                   ('settings.b2b_commissions'), ('settings.b2b')) AS m(key)
ON CONFLICT DO NOTHING;

WITH matrix (role_key, menu_key, rights) AS (VALUES
  ('super_admin', 'b2b.applications', 'VCEDX'),         ('administrator', 'b2b.applications', 'VE'),
  ('partnerships_manager', 'b2b.applications', 'VE'),
  ('super_admin', 'b2b.partners', 'VCEDX'),             ('administrator', 'b2b.partners', 'VCEX'),
  ('partnerships_manager', 'b2b.partners', 'VCEX'),
  ('super_admin', 'settings.b2b_templates', 'VCED'),    ('administrator', 'settings.b2b_templates', 'VCE'),
  ('super_admin', 'settings.b2b_commissions', 'VCED'),  ('administrator', 'settings.b2b_commissions', 'VCE'),
  ('partnerships_manager', 'settings.b2b_commissions', 'V'),
  ('super_admin', 'settings.b2b', 'VE'),                ('administrator', 'settings.b2b', 'VE')
)
UPDATE role_menu_permissions p
SET can_view   = position('V' IN m.rights) > 0,
    can_create = position('C' IN m.rights) > 0,
    can_edit   = position('E' IN m.rights) > 0,
    can_delete = position('D' IN m.rights) > 0,
    can_export = position('X' IN m.rights) > 0,
    can_assign = false
FROM matrix m
JOIN roles r ON r.key = m.role_key
WHERE p.role_id = r.id AND p.menu_key = m.menu_key;

-- Starting templates (placeholder wording until TEG supplies its own; templates are versioned).
INSERT INTO agreement_templates (organization_id, engagement_type, version, title, clauses)
SELECT o.id, t.engagement_type, 1, t.title, t.clauses::jsonb
FROM organizations o
CROSS JOIN (VALUES
  ('b2b_collaborator', 'B2B Collaborator Agreement', $json$[
    {"heading": "Parties", "applies": "company", "text": "This agreement is made between TEG Consultancy (\"TEG\") and {legal_name}, a company represented by {signatory_name} (the \"Collaborator\")."},
    {"heading": "Parties", "applies": "individual", "text": "This agreement is made between TEG Consultancy (\"TEG\") and {legal_name} (the \"Collaborator\"), acting in their own name."},
    {"heading": "Purpose", "applies": "always", "text": "The Collaborator refers prospective clients to TEG for the programmes listed in Annex 1. TEG runs each referred client's case from start to finish."},
    {"heading": "Client registration", "applies": "always", "text": "The Collaborator registers each client through the TEG partner portal. The first registration of a client is protected for 12 months from the client's last activity, as recorded by TEG."},
    {"heading": "Commission", "applies": "always", "text": "TEG pays the commission set out in Annex 1 for each client registered by the Collaborator, under the conditions stated there."},
    {"heading": "Confidentiality and data protection", "applies": "always", "text": "Each party keeps the other's information confidential and handles client personal data lawfully. The Collaborator confirms that each client has agreed to their details being shared with TEG."},
    {"heading": "Placeholder", "applies": "always", "text": "PLACEHOLDER WORDING - to be replaced with TEG's agreed B2B Collaborator template before use."}
  ]$json$),
  ('submission_agent', 'TEG as Submission Agent Agreement', $json$[
    {"heading": "Parties", "applies": "company", "text": "This agreement is made between TEG Consultancy (\"TEG\") and {legal_name}, a company represented by {signatory_name} (the \"Partner\")."},
    {"heading": "Parties", "applies": "individual", "text": "This agreement is made between TEG Consultancy (\"TEG\") and {legal_name} (the \"Partner\"), acting in their own name."},
    {"heading": "Purpose", "applies": "always", "text": "The Partner keeps the relationship with its clients. TEG prepares and files the applications for the programmes listed in Annex 1."},
    {"heading": "Client registration", "applies": "always", "text": "The Partner registers each client through the TEG partner portal before TEG starts work on the application."},
    {"heading": "Fees and commission", "applies": "always", "text": "The commercial terms for each programme are set out in Annex 1."},
    {"heading": "Confidentiality and data protection", "applies": "always", "text": "Each party keeps the other's information confidential and handles client personal data lawfully. The Partner confirms that each client has agreed to their details being shared with TEG."},
    {"heading": "Placeholder", "applies": "always", "text": "PLACEHOLDER WORDING - to be replaced with TEG's agreed Submission Agent template before use."}
  ]$json$)
) AS t(engagement_type, title, clauses)
WHERE NOT EXISTS (SELECT 1 FROM agreement_templates a WHERE a.organization_id = o.id AND a.engagement_type = t.engagement_type);
