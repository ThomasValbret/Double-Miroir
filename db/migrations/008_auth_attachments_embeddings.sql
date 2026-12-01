-- Phase install: auth accounts, attachments library, embedding index (pgvector optional).

-- Auth: password never stored in clear; only salted hash.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS password_algo TEXT NOT NULL DEFAULT 'scrypt';
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS auth_sessions (
  id UUID PRIMARY KEY,
  account_id UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS auth_sessions_account_id_idx ON auth_sessions (account_id);
CREATE INDEX IF NOT EXISTS auth_sessions_expires_at_idx ON auth_sessions (expires_at);

-- Library attachments (server-stored files, referenced later by notebooks).
CREATE TABLE IF NOT EXISTS attachments (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  project_id UUID REFERENCES projects (id) ON DELETE SET NULL,
  filename TEXT NOT NULL,
  content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
  byte_size BIGINT NOT NULL DEFAULT 0,
  content_hash TEXT NOT NULL,
  storage_ref TEXT NOT NULL,
  format TEXT NOT NULL DEFAULT 'unknown',
  parse_status TEXT NOT NULL DEFAULT 'pending',
  parse_result JSONB NOT NULL DEFAULT '{}'::jsonb,
  untrusted BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS attachments_profile_id_idx ON attachments (profile_id);
CREATE INDEX IF NOT EXISTS attachments_project_id_idx ON attachments (project_id);
CREATE INDEX IF NOT EXISTS attachments_content_hash_idx ON attachments (content_hash);

-- Embedding metadata (vectors may live in pgvector when extension is present).
CREATE TABLE IF NOT EXISTS embedding_docs (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  source_kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  dims INTEGER NOT NULL DEFAULT 0,
  content_preview TEXT NOT NULL DEFAULT '',
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (profile_id, source_kind, source_id, provider, model)
);

CREATE INDEX IF NOT EXISTS embedding_docs_profile_id_idx ON embedding_docs (profile_id);

-- Try pgvector; ignore if the extension is unavailable.
DO $$
BEGIN
  CREATE EXTENSION IF NOT EXISTS vector;
EXCEPTION
  WHEN OTHERS THEN
    RAISE NOTICE 'pgvector extension unavailable; embedding_vectors table skipped';
END $$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
    EXECUTE $sql$
      CREATE TABLE IF NOT EXISTS embedding_vectors (
        doc_id UUID PRIMARY KEY REFERENCES embedding_docs (id) ON DELETE CASCADE,
        embedding vector(768)
      )
    $sql$;
  END IF;
EXCEPTION
  WHEN OTHERS THEN
    RAISE NOTICE 'embedding_vectors not created';
END $$;

CREATE TABLE IF NOT EXISTS prompt_settings (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  value TEXT NOT NULL DEFAULT '',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (profile_id, key)
);

CREATE TABLE IF NOT EXISTS provider_settings (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  provider TEXT NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT true,
  api_base TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  -- Encrypted-at-rest placeholder (never store raw keys from the UI without wrapping).
  api_key_cipher TEXT NOT NULL DEFAULT '',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (profile_id, provider)
);
