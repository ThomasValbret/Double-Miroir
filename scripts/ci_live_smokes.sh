#!/usr/bin/env bash
# Smokes live facultatifs, bornés (€1 max déclaré via DM_LIVE_SMOKE_MAX_USD).
# Distingue : executed / skipped / failed. Ne doit jamais être un job requis.
set -u

echo "live_smoke_budget_usd=${DM_LIVE_SMOKE_MAX_USD:-1}"
status_gemini="not_executed"
status_openai="not_executed"
rc=0

if [ -n "${GEMINI_API_KEY:-}${GOOGLE_API_KEY:-}" ]; then
  echo "--- smoke-gemini ---"
  if dm smoke-gemini; then
    status_gemini="executed_ok"
  else
    status_gemini="executed_fail"
    rc=1
  fi
else
  echo "gemini: skipped (no GEMINI_API_KEY / GOOGLE_API_KEY)"
  status_gemini="not_executed_no_key"
fi

if [ -n "${OPENAI_API_KEY:-}" ]; then
  echo "--- smoke-openai (bounded) ---"
  if python3 scripts/ci_smoke_openai_bounded.py; then
    status_openai="executed_ok"
  else
    status_openai="executed_fail"
    rc=1
  fi
else
  echo "openai: skipped (no OPENAI_API_KEY)"
  status_openai="not_executed_no_key"
fi

echo "live_smoke_gemini=$status_gemini"
echo "live_smoke_openai=$status_openai"
exit "$rc"
