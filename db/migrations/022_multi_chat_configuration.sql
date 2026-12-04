-- Durable multi-chat topology; no execution implied by configuration.
CREATE TABLE IF NOT EXISTS multi_chat_configurations (
 conversation_id UUID PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
 revision BIGINT NOT NULL DEFAULT 0,
 config JSONB,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS conversation_provider_participation (
 conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
 profile_id UUID NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
 provider_family TEXT NOT NULL,
 run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
 recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(conversation_id,provider_family,run_id)
);
CREATE INDEX IF NOT EXISTS conversation_provider_recall_idx
 ON conversation_provider_participation(profile_id,provider_family,conversation_id);
-- Backfill only completed historical main runs with a usage receipt; no
-- temporary threads and no speculative participation from configured models.
INSERT INTO conversation_provider_participation(conversation_id,profile_id,provider_family,run_id,recorded_at)
SELECT r.conversation_id,r.profile_id,
 CASE WHEN replace(lower(r.provider),'_','-') LIKE 'openai-compatible%' THEN 'openai-compatible'
 ELSE replace(lower(r.provider),'_','-') END,r.id,r.updated_at
FROM runs r JOIN conversations c ON c.id=r.conversation_id AND c.profile_id=r.profile_id
WHERE c.temporary=false AND r.state='COMPLETE' AND r.provider IS NOT NULL AND r.provider<>''
 AND EXISTS(SELECT 1 FROM run_events e WHERE e.run_id=r.id AND e.event_type='run.usage'
 AND e.payload->>'kind' IN ('main','main_after_tools'))
ON CONFLICT DO NOTHING;
