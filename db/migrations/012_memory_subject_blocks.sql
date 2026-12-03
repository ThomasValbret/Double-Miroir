-- Lot 1: durable forget blocks re-import of the same subject until explicit rememorize.
-- Lexical FTS helper index (works without pgvector).

CREATE TABLE IF NOT EXISTS memory_subject_blocks (
  profile_id UUID NOT NULL,
  project_id UUID NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
  subject_key TEXT NOT NULL,
  blocked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  reason TEXT NOT NULL DEFAULT 'forget',
  PRIMARY KEY (profile_id, project_id, subject_key)
);

CREATE INDEX IF NOT EXISTS memory_subject_blocks_profile_idx
  ON memory_subject_blocks (profile_id);

-- Optional FTS expression index for French-friendly lexical search.
DO $$
BEGIN
  CREATE INDEX IF NOT EXISTS memory_items_content_fts_idx
    ON memory_items
    USING gin (to_tsvector('simple', coalesce(content, '') || ' ' || coalesce(subject_key, '')));
EXCEPTION
  WHEN OTHERS THEN
    RAISE NOTICE 'memory FTS index skipped: %', SQLERRM;
END $$;
