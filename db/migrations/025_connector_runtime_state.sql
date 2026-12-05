-- Local folder bindings and remote read sessions, not credentials.
CREATE TABLE IF NOT EXISTS connector_runtime_state (
    kind TEXT NOT NULL CHECK (kind IN ('local-folder', 'remote-session')),
    id UUID NOT NULL,
    profile_id UUID NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    project_id UUID REFERENCES projects(id) ON DELETE CASCADE,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS connector_runtime_profile_idx
    ON connector_runtime_state (profile_id, kind);
