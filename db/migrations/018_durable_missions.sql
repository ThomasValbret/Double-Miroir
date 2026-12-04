-- Immutable run checkpoints and effect reservations survive process loss.
CREATE TABLE IF NOT EXISTS run_checkpoints (
  id TEXT PRIMARY KEY,
  run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  snapshot JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS run_checkpoints_run_idx ON run_checkpoints(run_id, created_at);
CREATE TABLE IF NOT EXISTS durable_tool_receipts (
  idempotency_key TEXT PRIMARY KEY,
  run_id UUID REFERENCES runs(id) ON DELETE CASCADE,
  receipt JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS durable_tool_receipts_run_idx ON durable_tool_receipts(run_id);
