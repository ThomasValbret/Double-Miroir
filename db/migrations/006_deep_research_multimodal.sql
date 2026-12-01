-- Phase 6: deep research workers, coverage, multimodal media + voice.

CREATE TABLE IF NOT EXISTS worker_jobs (
  id UUID PRIMARY KEY,
  kind TEXT NOT NULL,
  run_id UUID,
  profile_id UUID,
  project_id UUID,
  status TEXT NOT NULL DEFAULT 'pending',
  goal TEXT NOT NULL DEFAULT '',
  checkpoint_id TEXT,
  checkpoint_seq INTEGER NOT NULL DEFAULT 0,
  working_memory JSONB NOT NULL DEFAULT '{}'::jsonb,
  cost_usd_used DOUBLE PRECISION NOT NULL DEFAULT 0.0,
  steps_used INTEGER NOT NULL DEFAULT 0,
  result JSONB NOT NULL DEFAULT '{}'::jsonb,
  error TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS worker_jobs_run_id_idx ON worker_jobs (run_id);
CREATE INDEX IF NOT EXISTS worker_jobs_profile_id_idx ON worker_jobs (profile_id);
CREATE INDEX IF NOT EXISTS worker_jobs_status_idx ON worker_jobs (status);

CREATE TABLE IF NOT EXISTS worker_checkpoints (
  id TEXT PRIMARY KEY,
  job_id UUID NOT NULL REFERENCES worker_jobs (id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  status TEXT NOT NULL,
  working_memory JSONB NOT NULL DEFAULT '{}'::jsonb,
  cost_usd_used DOUBLE PRECISION NOT NULL DEFAULT 0.0,
  steps_used INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS worker_checkpoints_job_id_idx ON worker_checkpoints (job_id);

CREATE TABLE IF NOT EXISTS coverage_matrices (
  id UUID PRIMARY KEY,
  job_id UUID,
  question TEXT NOT NULL DEFAULT '',
  aspects JSONB NOT NULL DEFAULT '[]'::jsonb,
  cells JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS coverage_matrices_job_id_idx ON coverage_matrices (job_id);

CREATE TABLE IF NOT EXISTS research_contradictions (
  id UUID PRIMARY KEY,
  job_id UUID,
  aspect_key TEXT NOT NULL DEFAULT '',
  claim_a TEXT NOT NULL,
  claim_b TEXT NOT NULL,
  source_id_a UUID NOT NULL,
  source_id_b UUID NOT NULL,
  span_id_a UUID NOT NULL,
  span_id_b UUID NOT NULL,
  resolved BOOLEAN NOT NULL DEFAULT false,
  resolution_note TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS research_contradictions_job_id_idx ON research_contradictions (job_id);

CREATE TABLE IF NOT EXISTS media_artifacts (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  run_id UUID,
  modality TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  content_ref TEXT NOT NULL DEFAULT '',
  content_hash TEXT NOT NULL DEFAULT '',
  mime_type TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT 'stub',
  untrusted BOOLEAN NOT NULL DEFAULT true,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS media_artifacts_profile_id_idx ON media_artifacts (profile_id);

CREATE TABLE IF NOT EXISTS voice_sessions (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  run_id UUID,
  status TEXT NOT NULL DEFAULT 'idle',
  turn INTEGER NOT NULL DEFAULT 0,
  barge_in_enabled BOOLEAN NOT NULL DEFAULT true,
  last_transcript TEXT NOT NULL DEFAULT '',
  last_utterance_ref TEXT NOT NULL DEFAULT '',
  history JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS voice_sessions_profile_id_idx ON voice_sessions (profile_id);
