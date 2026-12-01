-- Phase 3: sources / spans, versioned artifacts, context assembly log anchors.

CREATE TABLE IF NOT EXISTS sources (
  id UUID PRIMARY KEY,
  uri TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'other',
  profile_id UUID,
  project_id UUID,
  retrieved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  untrusted BOOLEAN NOT NULL DEFAULT true,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS sources_profile_id_idx ON sources (profile_id);
CREATE INDEX IF NOT EXISTS sources_project_id_idx ON sources (project_id);

CREATE TABLE IF NOT EXISTS source_spans (
  id UUID PRIMARY KEY,
  source_id UUID NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
  start_offset INTEGER NOT NULL,
  end_offset INTEGER NOT NULL,
  text TEXT NOT NULL,
  page INTEGER,
  locator TEXT NOT NULL DEFAULT '',
  CHECK (start_offset >= 0 AND end_offset >= start_offset)
);

CREATE INDEX IF NOT EXISTS source_spans_source_id_idx ON source_spans (source_id);

CREATE TABLE IF NOT EXISTS citations (
  id UUID PRIMARY KEY,
  source_id UUID NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
  span_id UUID NOT NULL REFERENCES source_spans (id) ON DELETE CASCADE,
  claim TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS evidence_entries (
  id UUID PRIMARY KEY,
  run_id UUID,
  source_id UUID NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
  span_id UUID NOT NULL REFERENCES source_spans (id) ON DELETE CASCADE,
  citation_id UUID REFERENCES citations (id) ON DELETE SET NULL,
  tool_name TEXT NOT NULL DEFAULT '',
  untrusted BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS evidence_entries_run_id_idx ON evidence_entries (run_id);

CREATE TABLE IF NOT EXISTS artifacts (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  conversation_id UUID,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  latest_version INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS artifacts_profile_id_idx ON artifacts (profile_id);

CREATE TABLE IF NOT EXISTS artifact_versions (
  id UUID PRIMARY KEY,
  artifact_id UUID NOT NULL REFERENCES artifacts (id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  content_ref TEXT NOT NULL,
  content_hash TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  created_by_run_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (artifact_id, version)
);

CREATE TABLE IF NOT EXISTS context_assemblies (
  id UUID PRIMARY KEY,
  run_id UUID,
  profile_id UUID NOT NULL,
  project_id UUID,
  assembly_hash TEXT NOT NULL,
  tokens_used JSONB NOT NULL DEFAULT '{}'::jsonb,
  decision_log JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS context_assemblies_run_id_idx ON context_assemblies (run_id);
