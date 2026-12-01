-- Phase 4: environments, sandbox runs, git task approvals anchors.

CREATE TABLE IF NOT EXISTS environments (
  id UUID PRIMARY KEY,
  project_id UUID,
  name TEXT NOT NULL,
  image_ref TEXT NOT NULL DEFAULT '',
  recipe_name TEXT NOT NULL DEFAULT 'python-basic',
  recipe_version TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS environments_project_id_idx ON environments (project_id);

CREATE TABLE IF NOT EXISTS sandbox_executions (
  id UUID PRIMARY KEY,
  environment_id UUID REFERENCES environments (id) ON DELETE SET NULL,
  run_id UUID,
  isolation_backend TEXT NOT NULL,
  network_enabled BOOLEAN NOT NULL DEFAULT false,
  exit_code INTEGER,
  timed_out BOOLEAN NOT NULL DEFAULT false,
  request_hash TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS sandbox_executions_run_id_idx ON sandbox_executions (run_id);

CREATE TABLE IF NOT EXISTS git_task_branches (
  id UUID PRIMARY KEY,
  task_id TEXT NOT NULL UNIQUE,
  branch TEXT NOT NULL,
  run_id UUID,
  workdir TEXT NOT NULL DEFAULT '',
  tests_passed BOOLEAN NOT NULL DEFAULT false,
  secrets_clean BOOLEAN NOT NULL DEFAULT false,
  pushed BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS approvals (
  id UUID PRIMARY KEY,
  run_id UUID NOT NULL,
  action_summary TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS approvals_run_id_idx ON approvals (run_id);
