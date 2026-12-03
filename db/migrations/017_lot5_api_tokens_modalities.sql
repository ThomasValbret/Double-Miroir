-- Lot 5: application API tokens + attachment transcript / modality hints (017 — after 016).
-- Safe on empty DB and prior format. Preserves fils, réglages, souvenirs, connexions, corpus, assets.

CREATE TABLE IF NOT EXISTS api_tokens (
  id UUID PRIMARY KEY,
  account_id UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
  profile_id UUID NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
  name TEXT NOT NULL DEFAULT '',
  token_prefix TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  scopes JSONB NOT NULL DEFAULT '{}'::jsonb,
  rate_limit_per_minute INTEGER,
  expires_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  last_used_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS api_tokens_profile_id_idx ON api_tokens (profile_id);
CREATE INDEX IF NOT EXISTS api_tokens_account_id_idx ON api_tokens (account_id);
CREATE INDEX IF NOT EXISTS api_tokens_token_hash_idx ON api_tokens (token_hash);

-- Editable transcription / modality metadata on attachments (audio, OCR notes).
ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS transcript TEXT;

ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS transcript_edited BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE attachments
  ADD COLUMN IF NOT EXISTS modality TEXT NOT NULL DEFAULT '';
