-- Immutable cycle topology + revisioned cursor/step receipts. No provider calls on save.
CREATE TABLE IF NOT EXISTS multi_chat_cycles (
 id UUID PRIMARY KEY,
 conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
 profile_id UUID NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
 revision BIGINT NOT NULL DEFAULT 0,
 status TEXT NOT NULL CHECK (status IN ('PREPARING','RUNNING','PAUSING','PAUSED','STOPPING','STOPPED','COMPLETE','FAILED')),
 data JSONB NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS multi_chat_one_active_cycle ON multi_chat_cycles(conversation_id)
 WHERE status IN ('PREPARING','RUNNING','PAUSING','PAUSED','STOPPING');
CREATE INDEX IF NOT EXISTS multi_chat_cycle_thread ON multi_chat_cycles(conversation_id,created_at);
