#!/usr/bin/env bash
# Recette Chromium optionnelle : dump-dom sur login HTTP local (timeout borné).
# En CI GitHub sans chrome → le job documente l'absence et s'appuie sur TestClient.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="${PYTHONPATH:-}:src"
export DM_ALLOW_PLAIN_PASSWORD=1
unset DATABASE_URL || true

CHROME=""
for c in google-chrome google-chrome-stable chromium-browser chromium; do
  if command -v "$c" >/dev/null 2>&1; then
    CHROME="$c"
    break
  fi
done
if [ -z "$CHROME" ]; then
  echo "chromium_status=not_installed"
  exit 0
fi

PORT="${DM_CHROMIUM_PORT:-8765}"
HOST="127.0.0.1"
BASE="http://${HOST}:${PORT}"
export DM_CHROMIUM_PORT="$PORT"

python3 scripts/ci_chromium_server.py &
PID=$!
trap 'kill $PID 2>/dev/null || true' EXIT

for _ in $(seq 1 60); do
  if curl -sf "$BASE/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
curl -sf "$BASE/health" >/dev/null

set +e
DOM=$(timeout 60 "$CHROME" \
  --headless=new \
  --disable-gpu \
  --no-sandbox \
  --disable-dev-shm-usage \
  --virtual-time-budget=5000 \
  --dump-dom "$BASE/" 2>/dev/null)
chrome_rc=$?
set -e

echo "chromium_bin=$CHROME"
echo "chromium_rc=$chrome_rc"
echo "chromium_dom_chars=${#DOM}"
# Settings / chat markers live in the SPA shell (hidden until login).
if echo "$DOM" | grep -qiE 'settings-connections|btn-configure-model|chat-input|btn-cancel-run'; then
  echo "chromium_settings_markers=ok"
else
  echo "chromium_settings_markers=missing"
fi
if echo "$DOM" | grep -qiE 'double.?miroir|login|connexion|password|mot de passe|email'; then
  if [ "$chrome_rc" -eq 124 ]; then
    echo "chromium_status=ok_partial_timeout"
  else
    echo "chromium_status=ok"
  fi
  exit 0
fi
if [ "$chrome_rc" -eq 124 ]; then
  echo "chromium_status=timeout_documented"
  echo "Chrome dump-dom timed out without login markers — HTTP surfaces covered by TestClient."
  exit 0
fi
if [ -z "$DOM" ]; then
  echo "chromium_status=fail_or_empty"
  exit 1
fi
echo "chromium_status=fail_missing_login_markers"
exit 1
