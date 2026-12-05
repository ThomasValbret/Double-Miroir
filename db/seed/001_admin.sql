-- Retired insecure fixed-account seed. Initialize through dm seed-admin.
-- This is intentionally not an automatic migration; no data is modified.
DO $$ BEGIN
  RAISE EXCEPTION 'Use dm seed-admin for explicit, non-destructive administrator bootstrap';
END $$;
