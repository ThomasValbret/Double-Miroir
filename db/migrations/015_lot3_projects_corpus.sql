-- Lot 3: projets, connecteurs, corpus (015 — after 014).
-- Safe on empty DB and prior format. Preserves fils, réglages, souvenirs, connexions.

-- Project instructions already exist; add memory policy + versioned source URL.
ALTER TABLE projects
  ADD COLUMN IF NOT EXISTS memory_policy TEXT NOT NULL DEFAULT 'inherit';

ALTER TABLE projects
  ADD COLUMN IF NOT EXISTS source_url TEXT NOT NULL DEFAULT '';

ALTER TABLE projects
  ADD COLUMN IF NOT EXISTS source_url_version INTEGER NOT NULL DEFAULT 0;

ALTER TABLE projects
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

-- Attachment provenance / rights (legacy rows get defaults).
ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS provenance JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS rights JSONB NOT NULL DEFAULT '{"mode":"read","owner_only":true}'::jsonb;

ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS segment_version INTEGER NOT NULL DEFAULT 1;

ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ;

-- Versioned attachment segments (digest + provenance + rights).
CREATE TABLE IF NOT EXISTS attachment_segments (
  id UUID PRIMARY KEY,
  attachment_id UUID NOT NULL REFERENCES attachments (id) ON DELETE CASCADE,
  version INTEGER NOT NULL DEFAULT 1,
  path TEXT NOT NULL DEFAULT '',
  page INTEGER,
  start_offset INTEGER NOT NULL DEFAULT 0,
  end_offset INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'span',
  text TEXT NOT NULL DEFAULT '',
  digest TEXT NOT NULL DEFAULT '',
  provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
  rights JSONB NOT NULL DEFAULT '{"mode":"read","owner_only":true}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (attachment_id, version, path, start_offset, end_offset, kind)
);

CREATE INDEX IF NOT EXISTS attachment_segments_attachment_id_idx
  ON attachment_segments (attachment_id, version);

-- Project-scoped sources (attachments, folder paths, remote refs).
CREATE TABLE IF NOT EXISTS project_sources (
  id UUID PRIMARY KEY,
  project_id UUID NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id),
  kind TEXT NOT NULL DEFAULT 'attachment',
  label TEXT NOT NULL DEFAULT '',
  ref_id TEXT NOT NULL DEFAULT '',
  uri TEXT NOT NULL DEFAULT '',
  selected BOOLEAN NOT NULL DEFAULT true,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS project_sources_project_id_idx
  ON project_sources (project_id);

CREATE INDEX IF NOT EXISTS project_sources_profile_id_idx
  ON project_sources (profile_id);

-- Lexical corpus index (bounded retrieval under budget).
CREATE TABLE IF NOT EXISTS corpus_index_entries (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  source_kind TEXT NOT NULL DEFAULT 'attachment',
  source_id TEXT NOT NULL,
  attachment_id UUID,
  segment_id UUID,
  path TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  tokens TEXT NOT NULL DEFAULT '',
  digest TEXT NOT NULL DEFAULT '',
  byte_size INTEGER NOT NULL DEFAULT 0,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS corpus_index_project_id_idx
  ON corpus_index_entries (project_id);

CREATE INDEX IF NOT EXISTS corpus_index_profile_id_idx
  ON corpus_index_entries (profile_id);

CREATE INDEX IF NOT EXISTS corpus_index_tokens_idx
  ON corpus_index_entries (profile_id, project_id);

-- Local folder connectors (authorized root, read-only by default).
ALTER TABLE connectors
  ADD COLUMN IF NOT EXISTS config JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE connectors
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
