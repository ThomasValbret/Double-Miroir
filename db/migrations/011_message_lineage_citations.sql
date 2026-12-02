-- Étape 5: filiation d'édition (édition/régénération) + citations structurées.

ALTER TABLE messages
  ADD COLUMN IF NOT EXISTS parent_message_id UUID,
  ADD COLUMN IF NOT EXISTS supersedes_message_id UUID,
  ADD COLUMN IF NOT EXISTS lineage_kind TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS hidden BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS citation_refs JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE INDEX IF NOT EXISTS messages_parent_message_id_idx
  ON messages (parent_message_id)
  WHERE parent_message_id IS NOT NULL;
