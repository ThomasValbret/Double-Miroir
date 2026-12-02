-- Chat reliability: idempotent admission, run leases, message artifact refs.

ALTER TABLE messages
  ADD COLUMN IF NOT EXISTS artifact_refs JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS message_commands (
  idempotency_key TEXT PRIMARY KEY,
  conversation_id UUID NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id),
  run_id UUID NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
  user_message_id UUID NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
  provider TEXT NOT NULL,
  content_hash TEXT NOT NULL DEFAULT '',
  parent_run_id UUID REFERENCES runs (id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS message_commands_conversation_id_idx
  ON message_commands (conversation_id, created_at);

ALTER TABLE runs
  ADD COLUMN IF NOT EXISTS lease_owner TEXT,
  ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS attempt INTEGER NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS parent_run_id UUID,
  ADD COLUMN IF NOT EXISTS partial_result BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS run_leases (
  run_id UUID PRIMARY KEY REFERENCES runs (id) ON DELETE CASCADE,
  owner TEXT NOT NULL,
  until_ts TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
