-- =============================================================================
-- 0037 Processing P7: the partner's view of their clients' files.
-- Partners see the stage (client-facing label), missing documents and notes marked
-- for them, and upload checklist documents. Their uploads arrive as Received;
-- only TEG verifies.
-- =============================================================================

ALTER TABLE file_document_versions
  ADD COLUMN uploaded_by_partner_user_id uuid REFERENCES partner_users (id) ON DELETE SET NULL,
  ADD CONSTRAINT ck_file_document_versions_uploader
    CHECK (uploaded_by_user_id IS NULL OR uploaded_by_partner_user_id IS NULL);
COMMENT ON COLUMN file_document_versions.uploaded_by_partner_user_id
  IS 'Set when the partner uploaded this version from the Partner Portal (uploaded_by_user_id is then NULL).';

CREATE INDEX ix_processing_files_partner ON processing_files (partner_id, opened_at DESC)
  WHERE partner_id IS NOT NULL;
