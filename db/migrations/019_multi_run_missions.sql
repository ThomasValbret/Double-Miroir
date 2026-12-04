-- Durable mission cursor and optimistic concurrency. No separate inference runtime.
CREATE TABLE IF NOT EXISTS missions (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  revision BIGINT NOT NULL CHECK (revision >= 0),
  snapshot JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS missions_profile_idx ON missions(profile_id, created_at DESC);
