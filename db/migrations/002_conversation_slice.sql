-- Phase 2: messages linked to runs, versioned instructions, provider lock on runs.

CREATE TABLE IF NOT EXISTS messages (
  id UUID PRIMARY KEY,
  conversation_id UUID NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id),
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  untrusted BOOLEAN NOT NULL DEFAULT false,
  run_id UUID REFERENCES runs (id) ON DELETE SET NULL,
  run_event_seq BIGINT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS messages_conversation_id_idx ON messages (conversation_id, created_at);
CREATE INDEX IF NOT EXISTS messages_run_id_idx ON messages (run_id);

CREATE TABLE IF NOT EXISTS instruction_versions (
  id UUID PRIMARY KEY,
  layer TEXT NOT NULL,
  version TEXT NOT NULL,
  content TEXT NOT NULL,
  untrusted BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (layer, version)
);

ALTER TABLE profiles
  ADD COLUMN IF NOT EXISTS instructions TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS instructions_version TEXT NOT NULL DEFAULT 'profile:1';

ALTER TABLE projects
  ADD COLUMN IF NOT EXISTS instructions_version TEXT NOT NULL DEFAULT 'project:1';

ALTER TABLE runs
  ADD COLUMN IF NOT EXISTS provider TEXT,
  ADD COLUMN IF NOT EXISTS model TEXT,
  ADD COLUMN IF NOT EXISTS prompt_package_id UUID,
  ADD COLUMN IF NOT EXISTS instruction_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS user_message_id UUID,
  ADD COLUMN IF NOT EXISTS assistant_message_id UUID;

CREATE TABLE IF NOT EXISTS project_members (
  project_id UUID NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  PRIMARY KEY (project_id, profile_id)
);
