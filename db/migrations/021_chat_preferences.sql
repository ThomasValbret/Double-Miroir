-- Owner settings are separate from prompt packages and learned memory.
CREATE TABLE IF NOT EXISTS chat_profile_preferences (
 id UUID PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
 revision BIGINT NOT NULL DEFAULT 0,
 settings JSONB NOT NULL DEFAULT '{}'::jsonb,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS chat_thread_preferences (
 id UUID PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
 revision BIGINT NOT NULL DEFAULT 0,
 settings JSONB NOT NULL DEFAULT '{}'::jsonb,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_conversation_profile_idx ON runs(conversation_id,profile_id);
CREATE INDEX IF NOT EXISTS run_events_call_usage_idx ON run_events(run_id,seq)
 WHERE event_type IN ('run.call_record','run.usage');
