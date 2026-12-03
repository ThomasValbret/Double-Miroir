-- Lot 4: durable canvas pins + asset provenance helpers (016 — after 015).
-- Safe on empty DB and prior format. Preserves fils, réglages, souvenirs, connexions, corpus.

-- Canvas pins queued for the next turn (version actually used after restart).
CREATE TABLE IF NOT EXISTS canvas_pins (
  id UUID PRIMARY KEY,
  conversation_id UUID NOT NULL,
  profile_id UUID,
  artifact_id UUID NOT NULL,
  version INTEGER NOT NULL,
  from_version INTEGER,
  run_id UUID,
  message_id UUID,
  title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT '',
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  consumed BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS canvas_pins_conversation_id_idx
  ON canvas_pins (conversation_id, consumed, created_at);

-- Optional run link on attachments (exec-produced assets).
ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS run_id UUID;

CREATE INDEX IF NOT EXISTS attachments_run_id_idx
  ON attachments (run_id)
  WHERE run_id IS NOT NULL;

-- Ensure artifact language column exists for legacy bases that skipped 009.
ALTER TABLE artifacts
  ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT '';
