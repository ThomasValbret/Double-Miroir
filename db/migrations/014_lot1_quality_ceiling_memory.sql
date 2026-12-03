-- Lot 1 qualité / plafond / mémoire (014 — after 013_provider_connections).
-- Safe on empty DB and prior format. Preserves fils, réglages, souvenirs.

-- Persistent generation ceilings (profile base + thread surcharge).
ALTER TABLE profiles
  ADD COLUMN IF NOT EXISTS generation_ceiling TEXT NOT NULL DEFAULT 'auto';

ALTER TABLE conversations
  ADD COLUMN IF NOT EXISTS generation_ceiling TEXT NOT NULL DEFAULT '';

-- Memory epistemic type + scope + origin/passage (correctable memory).
ALTER TABLE memory_items
  ADD COLUMN IF NOT EXISTS claim_type TEXT NOT NULL DEFAULT 'assertion';

ALTER TABLE memory_items
  ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'profile';

ALTER TABLE memory_items
  ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT '';

ALTER TABLE memory_items
  ADD COLUMN IF NOT EXISTS passage TEXT NOT NULL DEFAULT '';

ALTER TABLE memory_items
  ADD COLUMN IF NOT EXISTS conversation_id UUID;

CREATE INDEX IF NOT EXISTS memory_items_scope_idx
  ON memory_items (profile_id, scope);

CREATE INDEX IF NOT EXISTS memory_items_conversation_id_idx
  ON memory_items (conversation_id);

CREATE INDEX IF NOT EXISTS memory_items_claim_type_idx
  ON memory_items (profile_id, claim_type);

-- Durable versioned compaction (survives process restart).
CREATE TABLE IF NOT EXISTS conversation_compactions (
  id UUID PRIMARY KEY,
  conversation_id UUID NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id),
  version INTEGER NOT NULL DEFAULT 1,
  summary TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL DEFAULT '',
  message_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS conversation_compactions_conv_version_uidx
  ON conversation_compactions (conversation_id, version);

CREATE INDEX IF NOT EXISTS conversation_compactions_conv_idx
  ON conversation_compactions (conversation_id, version DESC);
