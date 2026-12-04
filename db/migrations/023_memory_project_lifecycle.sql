ALTER TABLE conversations ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS lifecycle_revision BIGINT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS conversations_archive_idx ON conversations(profile_id,archived,created_at);
