#!/usr/bin/env bash
# Apply all PostgreSQL migrations from zero (requires DATABASE_URL).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
if [[ -z "${DATABASE_URL:-}" && -f .env ]]; then
  # shellcheck disable=SC1091
  set -a
  source .env
  set +a
fi
: "${DATABASE_URL:?DATABASE_URL required}"
dm migrate --database-url "$DATABASE_URL"
echo "Migrations applied."
