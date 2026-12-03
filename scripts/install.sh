#!/usr/bin/env bash
# Turnkey local install: deps, env, optional Postgres, migrate, seed admin, TLS certs, start.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "==> Double-Miroir install (clef en main)"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "python3 required" >&2
  exit 1
fi

if [[ ! -d .venv ]]; then
  echo "==> Creating venv"
  "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> Installing Python package"
pip install -U pip
pip install -e ".[dev]"
pip install -e ".[ocr]" 2>/dev/null || true

if [[ ! -f .env ]]; then
  echo "==> Writing .env from .env.example"
  cp .env.example .env
fi
# shellcheck disable=SC1091
set -a
source .env
set +a

export DM_ALLOW_PLAIN_PASSWORD="${DM_ALLOW_PLAIN_PASSWORD:-1}"
export DATABASE_URL="${DATABASE_URL:-postgresql://double_miroir:double_miroir@localhost:5432/double_miroir}"

echo "==> Connexions live (facultatives — zéro OK)"
_check_opt() {
  local name="$1"
  shift
  local miss=()
  local v
  for v in "$@"; do
    if [[ -z "${!v:-}" ]]; then
      miss+=("$v")
    fi
  done
  if ((${#miss[@]})); then
    echo "    · $name — non configuré (${miss[*]}) — ajoutable dans Réglages"
  else
    echo "    ✓ $name — env présente (bootstrap)"
  fi
}
_check_opt "openai" OPENAI_API_KEY
_check_opt "anthropic" ANTHROPIC_API_KEY
_check_opt "mistral" MISTRAL_API_KEY
_check_opt "openai-compatible" OPENAI_COMPAT_BASE_URL OPENAI_COMPAT_API_KEY
echo "    (les secrets restent côté serveur ; jamais coller de valeurs dans le chat)"

if command -v docker >/dev/null 2>&1; then
  echo "==> Starting Postgres (docker compose)"
  docker compose up -d db
  echo "==> Waiting for Postgres"
  for _ in $(seq 1 40); do
    if docker compose exec -T db pg_isready -U double_miroir -d double_miroir >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  echo "==> Applying migrations"
  dm migrate --database-url "$DATABASE_URL" || dm migrate
  echo "==> Seeding admin"
  dm seed-admin --email "${DM_ADMIN_EMAIL:-admin@localhost}" --password "${DM_ADMIN_PASSWORD:-change-me-now}"
else
  echo "==> docker not found — skipping Postgres. In-memory auth/chat still work."
  echo "    Set DATABASE_URL and install Postgres/pgvector when ready, then: dm migrate && dm seed-admin"
fi

CERT_DIR="${DM_CERT_DIR:-$ROOT/.dm-data/certs}"
mkdir -p "$CERT_DIR"
if [[ ! -f "$CERT_DIR/cert.pem" || ! -f "$CERT_DIR/key.pem" ]]; then
  echo "==> Generating local TLS certificate"
  openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "$CERT_DIR/key.pem" \
    -out "$CERT_DIR/cert.pem" \
    -days 365 \
    -subj "/CN=localhost" >/dev/null 2>&1
fi

if command -v npm >/dev/null 2>&1 && [[ -f web/package.json ]]; then
  echo "==> Building web UI (optional)"
  (cd web && npm install && npm run build) || echo "web build skipped"
fi

HOST="${DM_HOST:-127.0.0.1}"
PORT="${DM_PORT:-8443}"
echo "==> Starting TLS server on https://${HOST}:${PORT}"
echo "    Admin: ${DM_ADMIN_EMAIL:-admin@localhost} / (password from DM_ADMIN_PASSWORD or change-me-now)"
echo "    UI: open the URL, accept the self-signed cert, login."
export DM_TLS=1
exec dm serve --host "$HOST" --port "$PORT" --tls \
  --ssl-certfile "$CERT_DIR/cert.pem" \
  --ssl-keyfile "$CERT_DIR/key.pem"
