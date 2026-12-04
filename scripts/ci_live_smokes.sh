#!/usr/bin/env bash
# Smokes live facultatifs, bornés.
# Partie IV : envelope €2 via DM_LIVE_PARTIE_IV_MAX_USD (défaut 2).
# Distingue : executed / skipped / failed. Ne doit jamais être un job requis.
set -u

# Paid calls are operator opt-in, not part of an ordinary PR/push.
if [[ "${GITHUB_ACTIONS:-}" == "true" && "${DM_RUN_LIVE_SMOKES:-0}" != "1" ]]; then
  echo "live_smokes=not_executed_explicit_opt_in_required"
  exit 0
fi

echo "live_smoke_budget_usd=${DM_LIVE_SMOKE_MAX_USD:-1}"
echo "live_partie_iv_budget_usd=${DM_LIVE_PARTIE_IV_MAX_USD:-2}"
status_gemini="not_executed"
status_openai="not_executed"
status_partie_iv="not_executed"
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

echo "--- smoke-partie-iv (≤€2) ---"
export DM_LIVE_PARTIE_IV_MAX_USD="${DM_LIVE_PARTIE_IV_MAX_USD:-2}"
if PYTHONPATH=src python3 scripts/ci_live_partie_iv.py; then
  status_partie_iv="executed_ok"
else
  status_partie_iv="executed_fail"
  rc=1
fi

echo "live_smoke_gemini=$status_gemini"
echo "live_smoke_openai=$status_openai"
echo "live_smoke_partie_iv=$status_partie_iv"
exit "$rc"
