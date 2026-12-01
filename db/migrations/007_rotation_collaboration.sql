-- Phase 7: provider rotation metadata, collaboration, quotas, retention.

CREATE TABLE IF NOT EXISTS spaces (
  id UUID PRIMARY KEY,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  owner_profile_id UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS spaces_owner_idx ON spaces (owner_profile_id);

CREATE TABLE IF NOT EXISTS project_memberships (
  id UUID PRIMARY KEY,
  project_id UUID NOT NULL,
  profile_id UUID NOT NULL,
  role TEXT NOT NULL,
  space_id UUID,
  invited_by UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, profile_id)
);

CREATE INDEX IF NOT EXISTS project_memberships_project_idx ON project_memberships (project_id);
CREATE INDEX IF NOT EXISTS project_memberships_profile_idx ON project_memberships (profile_id);

CREATE TABLE IF NOT EXISTS comments (
  id UUID PRIMARY KEY,
  project_id UUID NOT NULL,
  author_profile_id UUID NOT NULL,
  target_type TEXT NOT NULL,
  target_id TEXT NOT NULL,
  body TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS comments_project_idx ON comments (project_id);

CREATE TABLE IF NOT EXISTS reviews (
  id UUID PRIMARY KEY,
  project_id UUID NOT NULL,
  artifact_id UUID,
  run_id UUID,
  author_profile_id UUID NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  summary TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at TIMESTAMPTZ,
  decided_by UUID
);

CREATE INDEX IF NOT EXISTS reviews_project_idx ON reviews (project_id);

CREATE TABLE IF NOT EXISTS collaboration_approvals (
  id UUID PRIMARY KEY,
  project_id UUID NOT NULL,
  review_id UUID,
  requester_profile_id UUID NOT NULL,
  approver_profile_id UUID,
  action_summary TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS collaboration_approvals_project_idx
  ON collaboration_approvals (project_id);

CREATE TABLE IF NOT EXISTS provider_packs (
  provider TEXT PRIMARY KEY,
  model TEXT NOT NULL,
  pack JSONB NOT NULL DEFAULT '{}'::jsonb,
  available BOOLEAN NOT NULL DEFAULT true,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS failover_events (
  id UUID PRIMARY KEY,
  source_run_id UUID NOT NULL,
  new_run_id UUID NOT NULL,
  from_provider TEXT,
  to_provider TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  degradation JSONB NOT NULL DEFAULT '{}'::jsonb,
  portable_checkpoint_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS failover_events_source_run_idx ON failover_events (source_run_id);

CREATE TABLE IF NOT EXISTS quota_buckets (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  max_requests INTEGER NOT NULL DEFAULT 100,
  max_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 10.0,
  requests_used INTEGER NOT NULL DEFAULT 0,
  cost_usd_used DOUBLE PRECISION NOT NULL DEFAULT 0.0,
  window_seconds INTEGER NOT NULL DEFAULT 3600,
  window_started_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS quota_buckets_profile_idx ON quota_buckets (profile_id);

CREATE TABLE IF NOT EXISTS retention_policies (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  retain_days INTEGER NOT NULL DEFAULT 90,
  export_enabled BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS retention_policies_profile_idx ON retention_policies (profile_id);

CREATE TABLE IF NOT EXISTS cost_entries (
  id UUID PRIMARY KEY,
  run_id UUID NOT NULL,
  label TEXT NOT NULL DEFAULT 'model',
  cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
  provider TEXT,
  model TEXT,
  step TEXT,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS cost_entries_run_id_idx ON cost_entries (run_id);
