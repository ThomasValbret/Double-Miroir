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
# An explicit DSN from the calling shell wins over the legacy .env template.
inherited_dsn="${DATABASE_URL:-}"
set -a
source .env
set +a
if [[ -n "$inherited_dsn" ]]; then
  export DATABASE_URL="$inherited_dsn"
fi
export DM_ALLOW_PLAIN_PASSWORD="${DM_ALLOW_PLAIN_PASSWORD:-1}"
default_dsn="postgresql://double_miroir:double_miroir@localhost:5432/double_miroir"
mode="${DM_INSTALL_DB_MODE:-auto}"
if [[ "$mode" == auto ]]; then
  if [[ -n "${DATABASE_URL:-}" ]]; then mode=external; else mode=docker; fi
fi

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

case "$mode" in
  docker)
    if [[ -n "${DATABASE_URL:-}" && "$DATABASE_URL" != "$default_dsn" ]]; then
      echo "Docker mode conflicts with a configured external DATABASE_URL; refusing to switch databases." >&2
      exit 1
    fi
    if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
      echo "Docker Compose unavailable. Configure native PostgreSQL and DATABASE_URL, or use the managed console installer (native mode)." >&2
      exit 1
    fi
    export DATABASE_URL="$default_dsn"
    echo "==> Starting Postgres (docker compose)"
    docker compose up -d db
    echo "==> Waiting for Postgres"
    ready=0
    for _ in $(seq 1 40); do
      if docker compose exec -T db pg_isready -U double_miroir -d double_miroir >/dev/null 2>&1; then
        ready=1; break
      fi
      sleep 1
    done
    if [[ "$ready" != 1 ]]; then echo "PostgreSQL not ready; refusing to start." >&2; exit 1; fi
    ;;
  external)
    if [[ -z "${DATABASE_URL:-}" ]]; then echo "DATABASE_URL required for existing PostgreSQL." >&2; exit 1; fi
    export DATABASE_URL
    echo "==> Using configured PostgreSQL (no Docker startup)"
    ;;
  *) echo "Invalid DM_INSTALL_DB_MODE (auto, docker or external expected)." >&2; exit 1 ;;
esac
echo "==> Applying migrations"
if ! dm migrate; then
  echo "PostgreSQL migration/connection failed. Start the configured database and check DATABASE_URL. No volatile fallback or database switch." >&2
  exit 1
fi
echo "==> Seeding admin"
dm seed-admin --email "${DM_ADMIN_EMAIL:-admin@localhost}" --password "${DM_ADMIN_PASSWORD:-change-me-now}"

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
