-- Code canvas: language hint on artifacts (preview / editor).

ALTER TABLE artifacts
  ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT '';
