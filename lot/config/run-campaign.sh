#!/bin/bash
# Campagne E : verification de gpt-6-luna apres correctif du provider (JOURNAL.md, entree 30).
# Correctifs appliques : max_completion_tokens (max_tokens = HTTP 400), temperature omise
# (seule la valeur par defaut 1 est acceptee), reasoning_effort='none' force quand des outils
# passent par /v1/chat/completions (sinon HTTP 400 de la famille luna).
# Cle : ligne OPENAI_API_KEY du bloc "Double-Miroir :" de /home/work/.sec/.yek (jamais affichee).
# Budget : reservations attendues ~0,03 USD, reel ~0,002 USD ; cumul reel ~0,35 EUR / 3 EUR.
cd /home/work/DoubleMiroirWork/Double-Miroir || exit 1
while IFS= read -r line; do
  case "$line" in
    *=*) export "${line%%=*}=${line#*=}" ;;
  esac
done < <(awk '/^Double-Miroir[[:space:]]*:/{f=1;next} /^[^[:space:]].*:/{f=0} f&&/=/' /home/work/.sec/.yek)

echo "=== campagne E : gpt-6-luna (repeats 1) ===" >> campaign-relances.log
.venv/bin/dm evals campaign \
  --live \
  --config campaign-luna.json \
  --repeats 1 \
  --budget-usd 0.15 \
  --max-calls 50 \
  --deadline-seconds 3600 \
  --output-limit 1024 \
  --report campaign-luna-live.jsonl > campaign-luna-live.log 2>&1
echo "exit_E=$?" >> campaign-relances.log

tmux wait-for -S dm-campaign-done
