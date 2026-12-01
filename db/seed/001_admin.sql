-- Minimal admin seed (password: change-me). Hash is scrypt with fixed salt for bootstrap only.
-- Prefer `dm seed-admin` which generates a proper random salt; this SQL is a fallback.

INSERT INTO accounts (id, email, password_hash, password_algo, is_admin, created_at, updated_at)
VALUES (
  '00000000-0000-4000-8000-000000000001',
  'admin@localhost',
  'scrypt$16384$8$1$ZG91YmxlLW1pcm9pci1zZWVkLXNhbHQ=$placeholder',
  'scrypt',
  true,
  now(),
  now()
)
ON CONFLICT (email) DO NOTHING;

INSERT INTO profiles (id, account_id, display_name, created_at)
VALUES (
  '00000000-0000-4000-8000-000000000002',
  '00000000-0000-4000-8000-000000000001',
  'Admin',
  now()
)
ON CONFLICT (id) DO NOTHING;
