-- Phase 5: advanced memory + connectors (OAuth stubs / ACL propagation anchors).

CREATE TABLE IF NOT EXISTS memory_items (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  kind TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '',
  explicit BOOLEAN NOT NULL DEFAULT false,
  preference_origin TEXT NOT NULL DEFAULT 'none',
  confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0,
  expires_at TIMESTAMPTZ,
  version INTEGER NOT NULL DEFAULT 1,
  parent_id UUID,
  status TEXT NOT NULL DEFAULT 'active',
  contradiction_of UUID,
  subject_key TEXT NOT NULL DEFAULT '',
  provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  forgotten_at TIMESTAMPTZ,
  purged BOOLEAN NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS memory_items_profile_id_idx ON memory_items (profile_id);
CREATE INDEX IF NOT EXISTS memory_items_project_id_idx ON memory_items (project_id);
CREATE INDEX IF NOT EXISTS memory_items_subject_key_idx ON memory_items (profile_id, subject_key);
CREATE INDEX IF NOT EXISTS memory_items_status_idx ON memory_items (status);

CREATE TABLE IF NOT EXISTS connectors (
  id UUID PRIMARY KEY,
  profile_id UUID NOT NULL,
  project_id UUID,
  kind TEXT NOT NULL DEFAULT 'other',
  provider_name TEXT NOT NULL,
  scopes JSONB NOT NULL DEFAULT '[]'::jsonb,
  status TEXT NOT NULL DEFAULT 'connected',
  oauth_handle TEXT NOT NULL DEFAULT '',
  sync_cursor TEXT NOT NULL DEFAULT '0',
  source_acl JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS connectors_profile_id_idx ON connectors (profile_id);
CREATE INDEX IF NOT EXISTS connectors_status_idx ON connectors (status);

CREATE TABLE IF NOT EXISTS connector_sync_receipts (
  id UUID PRIMARY KEY,
  connector_id UUID NOT NULL REFERENCES connectors (id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  items_fetched INTEGER NOT NULL DEFAULT 0,
  cursor_before TEXT NOT NULL DEFAULT '',
  cursor_after TEXT NOT NULL DEFAULT '',
  source_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
  ok BOOLEAN NOT NULL DEFAULT true,
  detail JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS connector_sync_receipts_connector_id_idx
  ON connector_sync_receipts (connector_id);
