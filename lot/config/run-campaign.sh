#!/bin/bash
# Essais complémentaires : 4mini, 5.3-nano, 7-luna (voir DoubleMiroirWork/JOURNAL.md, entrée 24).
# Les essais sur 4o (gpt-4o) ont épuisé le plafond de 0,85 USD seuls (13 paires, charge 0,47 USD).
# Budget 3 € : charges cumulées 2,79 USD ; ce relais est plafonné à 0,30 USD
# (total worst-case 3,09 USD ≈ 2,87 € ≤ 3 €, EUR/USD ≈ 1,078 le 2026-12-11).
# Clé dédiée : bloc "Double-Miroir :" de /home/work/.sec/.yek, exportée en OPENAI_API_KEY
# (key_env des cibles), jamais affichée.
cd /home/work/DoubleMiroirWork/Double-Miroir || exit 1
KEY=$(awk '/^Double-Miroir[[:space:]]*:/{f=1;next} f&&/=/{sub(/^[^=]*=/,"");print;exit}' /home/work/.sec/.yek)
export OPENAI_API_KEY="$KEY"
.venv/bin/dm evals campaign \
  --live \
  --config campaign-rest.json \
  --repeats 1 \
  --budget-usd 0.30 \
  --max-calls 120 \
  --deadline-seconds 7200 \
  --output-limit 1024 \
  --report campaign-live-rest.jsonl > campaign-live-rest.log 2>&1
status=$?
echo "exit_status=$status" >> campaign-live-rest.log
tmux wait-for -S dm-campaign-done
