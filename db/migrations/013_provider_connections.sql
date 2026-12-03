-- Lot 2: durable provider connections (UI + env bootstrap).
-- Compatible empty DB and legacy provider_settings rows.

CREATE TABLE IF NOT EXISTS provider_connections (
  id UUID PRIMARY KEY,
  profile_id UUID REFERENCES profiles (id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  models JSONB NOT NULL DEFAULT '[]'::jsonb,
  base_url TEXT NOT NULL DEFAULT '',
  enabled BOOLEAN NOT NULL DEFAULT true,
  revision INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL DEFAULT 'ui',
  configured BOOLEAN NOT NULL DEFAULT true,
  authenticated BOOLEAN NOT NULL DEFAULT false,
  inference_ok BOOLEAN NOT NULL DEFAULT false,
  verified_capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,
  efforts JSONB NOT NULL DEFAULT '["auto","rapide","approfondi"]'::jsonb,
  api_key_sealed TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS provider_connections_profile_id_idx
  ON provider_connections (profile_id);
CREATE INDEX IF NOT EXISTS provider_connections_kind_idx
  ON provider_connections (kind);
CREATE INDEX IF NOT EXISTS provider_connections_enabled_idx
  ON provider_connections (enabled);

-- Import legacy provider_settings once (no sealed secrets → authenticated=false).
INSERT INTO provider_connections (
  id, profile_id, kind, label, models, base_url, enabled, revision, source,
  configured, authenticated, inference_ok, verified_capabilities, efforts,
  api_key_sealed, created_at, updated_at
)
SELECT
  ps.id,
  ps.profile_id,
  ps.provider,
  ps.provider,
  CASE
    WHEN COALESCE(ps.model, '') <> '' THEN jsonb_build_array(ps.model)
    ELSE '[]'::jsonb
  END,
  COALESCE(ps.api_base, ''),
  COALESCE(ps.enabled, true),
  1,
  'legacy',
  true,
  CASE WHEN COALESCE(ps.api_key_cipher, '') <> '' THEN true ELSE false END,
  false,
  '{}'::jsonb,
  '["auto","rapide","approfondi"]'::jsonb,
  COALESCE(ps.api_key_cipher, ''),
  COALESCE(ps.updated_at, now()),
  COALESCE(ps.updated_at, now())
FROM provider_settings ps
WHERE NOT EXISTS (
  SELECT 1 FROM provider_connections pc WHERE pc.id = ps.id
)
AND NOT EXISTS (
  SELECT 1 FROM provider_connections pc
  WHERE pc.profile_id = ps.profile_id AND pc.kind = ps.provider AND pc.source = 'legacy'
);
