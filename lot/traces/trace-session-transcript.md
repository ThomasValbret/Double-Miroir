# 🪞 MIROIR: Installer et évaluer Double-Miroir (01a263bc-c150-7419-923d-3b0cb2ef2a53) · 6 turns · 2026-12-11 06:19–06:37 · 243 records
Detail: user full, assistant full, thinking omit, call normal, result omit
#1 · 06:19 · user: Créer un dossier DoubleMiroirWork et téléchage le projet dedans depuis github DoubleMiroir sur mon repo
call bash: mkdir -p DoubleMiroirWork && gh repo list --limit 100 2>&1 | head -30; echo "---"; git config --global user.name; git c… · ✗2.7K
call bash: gh repo clone ThomasValbret/Double-Miroir DoubleMiroirWork/Double-Miroir 2>&1 | tail -5 · ✓63
call bash: ls DoubleMiroirWork/Double-Miroir | head -20; echo "---"; cd DoubleMiroirWork/Double-Miroir && git log --oneline -3 · ✓391
assistant: ✅ Fait.
  
  - **`/home/work/DoubleMiroirWork/`** créé
  - **`ThomasValbret/Double-Miroir`** cloné dedans → `DoubleMiroirWork/Double-Miroir/` (HEAD `b87657e`, branche principale)
  
  Contenu : `src/`, `tests/`, `db/`, `docs/`, `evals/`, `sandbox/`, `scripts/`, `contracts/`, `docker-compose.yml`, `pyproject.toml`.
#2 · 06:23 · user: Depuis le dépôt Double-Miroir, dans ton environnement Python habituel :
  git pull --ff-only
  pip install -e ".[dev]"
  dm evals campaign --help
  
  
  2. Vérifier gratuitement le fonctionnement
  dm evals campaign \
    --repeats 1 \
    --output-limit 1024 \
    --report campaign-fixture.jsonl
  
  
  3. Configurer les modèles réels
  Créer un fichier campaign.json. Par exemple, pour Ollama Cloud :
  {
    "targets": [
      {
        "id": "ollama-gemma",
        "provider": "ollama-cloud",
        "model": "gemma4:31b",
        "key_env": "OLLAMA_API_KEY",
        "input_usd_per_million": 0.14,
        "output_usd_per_million": 0.40
      }
    ]
  }
  
  
  Tu peux ajouter autant de modèles et de fournisseurs que nécessaire, dans la limite de 32 cibles. Vérifie leurs tarifs avant lancement.
  
  Les clés API doivent être disponibles dans l'environnement du terminal. La campagne ne récupère volontairement pas les clés enregistrées dans l'interface graphique.
  4. Lancer la campagne complète
  Je commencerais par trois répétitions, avec un budget global estimé de 5 dollars :
  dm evals campaign \
    --live \
    --config campaign.json \
    --repeats 3 \
    --budget-usd 5 \
    --max-calls 400 \
    --deadline-seconds 7200 \
    --output-limit 8192 \
    --report campaign-live.jsonl
  
  
  Tu peux la lancer dans tmux pour éviter qu'une déconnexion SSH interrompe l'expérience.
  5. Récupérer les résultats
  dm evals report campaign-live.jsonl  Tu peux utiliser la clef dédié trouvable dans work/.sec/.yek
call todo: init · ✓871
call bash: cd NimAgentLibrary 2>/dev/null; cd /home/work/DoubleMiroirWork/Double-Miroir && git pull --ff-only 2>&1 | tail -3 · ✓51
call bash: which python3 pip uv dm 2>&1; echo "---venv---"; ls -d /home/work/.venv /home/work/DoubleMiroirWork/Double-Miroir/.venv… · ✓229
call read: DoubleMiroirWork/Double-Miroir/pyproject.toml · ✓1.5K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && pip install -e ".[dev]" 2>&1 | tail -6 · ✓440
call bash: awk '{ if (match($0, /^[A-Za-z_][A-Za-z0-9_]*=/)) { split($0,a,"="); printf "kv:%s vlen=%d\n", a[1], length($0)-length(… · ✓242
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && (python3 -m venv .venv 2>/dev/null && echo "venv: stdlib" || (uv venv .… · ✓111
call bash: grep -v '=' /home/work/.sec/.yek | grep -v '^[[:space:]]*$' · ✓105
call grep: ollama|key_env|provider @ DoubleMiroirWork/Double-Miroir/evals · ✓3K
#3 · 06:24 · user: Documente tout, chaque action que tu fais et le résultat
call write: DoubleMiroirWork/JOURNAL.md · ✓60
call wait: {} · ✓602
call bash: ls /home/work/DoubleMiroirWork/Double-Miroir/src/double_miroir/adapters/providers/ && wc -l /home/work/DoubleMiroirWork… · ✓453
call grep ×2: `ollama[-_]?cloud|"ollama"|'ollama'`, `key_env|getenv|environ|budget|max_calls|deadline|repeats|ou…` · ✓7.2K
[async-result] (python3 -m venv .venv 2>/dev/null && echo "venv: stdlib" || (uv venv .venv --seed -q && echo "venv: uv")) && .venv/b...
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && .venv/bin/dm evals campaign --help · ✓1.1K
call read: DoubleMiroirWork/Double-Miroir/src/double_miroir/adapters/providers/ollama_cloud.py · ✓1.4K
call edit: DoubleMiroirWork/JOURNAL.md · ✓652
call edit: DoubleMiroirWork/JOURNAL.md · ✓1.9K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && time .venv/bin/dm evals campaign --repeats 1 --output-limit 1024 --repo… · ✓593
call read: DoubleMiroirWork/Double-Miroir/evals/campaign.py:80-170 · ✓4.2K
call web_search: ollama.com pricing API cloud models gemma4 gpt-oss glm per million tokens · ✓37K
call edit: DoubleMiroirWork/JOURNAL.md · ✓619
call todo: done · ✓629
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && (which tmux >/dev/null && echo tmux:OK || echo tmux:ABSENT) && ls -la c… · ✓829
call read: DoubleMiroirWork/Double-Miroir/evals/campaign.py:290-345 · ✓3K
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.5K
call grep: keys|key_env|getenv @ DoubleMiroirWork/Double-Miroir/evals/campaign.py · ✓1.1K
call write: DoubleMiroirWork/Double-Miroir/campaign.json · ✓76
call edit: DoubleMiroirWork/JOURNAL.md · ✓1K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && .venv/bin/dm evals campaign --config campaign.json --plan --repeats 3 -… · ✓953
call bash: KEY=$(awk '/^Double-Miroir[[:space:]]*:/{f=1;next} f&&/=/{sub(/^[^=]*=/,"");print;exit}' /home/work/.sec/.yek); code=$(… · ✓25
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.2K
call write: DoubleMiroirWork/run-campaign.sh · ✓103
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.1K
call bash: tmux start-server 2>/dev/null; { tmux wait-for dm-campaign-done && echo WAITER-SIGNALED; } & tmux new-session -d -s dm-… · ✓410
call edit: DoubleMiroirWork/JOURNAL.md · ✓1K
call wait: {} · ✓28
#4 · 06:26 · user: utilise la clef api, tu as 3 euros de budget
call bash: tmux kill-session -t dm-campaign 2>/dev/null && echo session-killed || echo no-session; sleep 1; tmux ls 2>/dev/null ||… · ✓132
call edit: DoubleMiroirWork/run-campaign.sh · ✓622
call edit: DoubleMiroirWork/JOURNAL.md · ✓2K
call write: proc://sh-1/kill · ✓406
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && head -c 400 campaign-live-aborted.jsonl; echo; echo ---; grep -o '"kind… · ✓618
call todo: start · ✓627
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && jq -r '.. | objects | to_entries[] | select((.key|test("usd")) and (.va… · ✓358
call todo: done · ✓574
call edit: DoubleMiroirWork/run-campaign.sh · ✓708
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.3K
call bash: tmux start-server 2>/dev/null; { tmux wait-for dm-campaign-done && echo WAITER-SIGNALED; } & tmux new-session -d -s dm-… · ✓101
#5 · 06:26 · user: Fait des essais avec des models différents : 4o 4mini 5.3-nano 7-luna
call bash: tmux ls 2>/dev/null; wc -l /home/work/DoubleMiroirWork/Double-Miroir/campaign-live.jsonl 2>/dev/null; tail -c 300 /home… · ✓124
call grep: `luna|nano|gpt-4o|4o-mini|4mini` · ✓4.2K
call read: DoubleMiroirWork/Double-Miroir/src/double_miroir/adapters/providers/allmodels.py · ✓3K
[async-result] tmux start-server 2>/dev/null; { tmux wait-for dm-campaign-done && echo WAITER-SIGNALED; } & tmux new-session -d -s d...
call bash: tmux ls 2>/dev/null || echo no-session; tmux kill-session -t dm-campaign 2>/dev/null && echo killed || echo already-don… · ✓548
call read: DoubleMiroirWork/Double-Miroir/scripts/ci_live_partie_iv.py · ✓2.2K
call grep: `luna|5\.3-nano|7-luna` · ✓13K
call web_search: "glm-5.3-nano" OR "5.3-nano" model pricing per million tokens · ✓41K
[async-result] { tmux wait-for dm-campaign-done && echo WAITER-SIGNALED; }
call bash: web_fetch --help >/dev/null 2>&1; web_fetch https://sovyron.com/data/catalog.json 2>/dev/null | grep -io '[a-z0-9._-]*\… · ✓781
call grep: 7-luna|5\.3-nano|5-3-nano|luna-7 @ /home/work · ✓16
call web_search: "gpt-5.6-luna" OR "gpt-7-luna" OR "luna-7" model API pricing input output per 1M tokens · ✓43K
call web_search: EUR USD exchange rate today December 2026 · ✓40K
call bash: true · ✓24
call grep: 4mini|5\.3-nano|7-luna|5\.3 nano @ /home/work · ✓1.7K
call web_search: "gpt-5.3-nano" OR "GLM-5.3-Nano" OR "gpt-5.3 nano" model API pricing · ✓40K
call web_search: "gpt-7-luna" OR "gpt 7 luna" OpenAI model pricing per 1M tokens · ✓41K
call edit: DoubleMiroirWork/JOURNAL.md · ✓1.5K
call bash: KEY=$(awk '/^Double-Miroir[[:space:]]*:/{f=1;next} f&&/=/{sub(/^[^=]*=/,"");print;exit}' /home/work/.sec/.yek); curl -s… · ✓421
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.3K
call todo: append · ✓751
call ask: <form> <p>Vérification gratuite via <code>GET /v1/models</code> (clé du bloc « Double-Miroir ») : l'API expose 100 modè… · ✓66
call write: DoubleMiroirWork/Double-Miroir/campaign.json · ✓76
call write: DoubleMiroirWork/run-campaign.sh · ✓65
call edit: DoubleMiroirWork/JOURNAL.md · ✓2.1K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && mv campaign-live.log campaign-live-aborted2.log 2>/dev/null && echo log… · ✓1.5K
call edit: DoubleMiroirWork/JOURNAL.md · ✓1.5K
call wait: {} · ✓290
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && echo "=== log (fin) ==="; tail -3 campaign-live.log; echo "=== rapport … · ✓51K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && .venv/bin/dm evals report campaign-live.jsonl | jq -r '.summary.groups … · ✓827
call write: DoubleMiroirWork/Double-Miroir/campaign-rest.json · ✓81
call write: DoubleMiroirWork/run-campaign.sh · ✓65
call edit: DoubleMiroirWork/JOURNAL.md · ✓3.8K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && .venv/bin/dm evals campaign --config campaign-rest.json --plan --repeat… · ✓532
call edit: DoubleMiroirWork/JOURNAL.md · ✓687
call wait: {} · ✓295
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && echo "exit: $(tail -1 campaign-live-rest.log)"; .venv/bin/dm evals repo… · ✓2.6K
call bash: f=/home/work/DoubleMiroirWork/Double-Miroir/campaign-live-rest.jsonl; jq -r '.event' $f | sort | uniq -c; echo "--- bud… · ✓19K
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && echo "--- cost_source (rest) ---"; grep -o '"cost_source": *"[^"]*"' ca… · ✓748
call edit: DoubleMiroirWork/JOURNAL.md · ✓921
call todo: done · ✓526
call edit: DoubleMiroirWork/JOURNAL.md · ✓4.4K
assistant: ✅ Terminé — tout est documenté dans **`DoubleMiroirWork/JOURNAL.md`** (25 entrées, chaque action + résultat).
  
  ## Essais des 4 modèles — résultats (`dm evals report`)
  
  | modèle demandé | modèle API | paires | passes raw | passes harness | verdict |
  |---|---|---|---|---|---|
  | 4o | `gpt-4o` | 13/14 | 3 | 3 | ✅ mesuré (arrêt budget avant la 14ᵉ) |
  | 4mini | `gpt-4o-mini` | 14/14 | 4 | 4 | ✅ mesuré (3 victoires harness) |
  | 5.3-nano | `gpt-5.4-nano`* | 11/14 | 9 (8/8 paired) | 8 | ✅ **meilleur score paired** ; 3 paires outillées inexploitables |
  | 7-luna | `gpt-6-luna`* | 0/14 | 0 | 0 | ⚠️ **inexploitable** : 14 paires « finies » mais 0 résultat mesurable |
  
  \* substitutions que tu as choisies (`gpt-5.3-nano` et `gpt-7-luna` n'existent pas sur l'API — vérifié via `GET /v1/models`, gratuit).
  
  **7-luna** : probable refus des appels outillés des modèles luna via `/v1/chat/completions` (même erreur HTTP 400 documentée pour gpt-5.6-luna : « use /v1/responses or set reasoning_effort to 'none' »). À rejouer via l'API Responses si tu veux le mesurer.
  
  ## Budget 3 € — trois mesures, honnêtement
  
  | mesure | total 4 exécutions | ≈ EUR |
  |---|---|---|
  | estimateur interne du rapport (tarif uniforme, **pas une facture**) | 4,30 USD | 4,00 € |
  | réservations du ledger (ce que les plafonds ont borné) | ≈ 3,33 USD | ≈ 3,09 € |
  | tokens réels × tarifs publiés (ordre de grandeur) | ≈ 0,3–0,5 USD | ≈ 0,3–0,45 € |
  
  L'outil le dit lui-même (`actual_invoice: not_verified`) : ses coûts sont des estimations à tarif uniforme — prouvé puisque `4o` et `4mini` pèsent exactement le même coût alors que leurs tarifs diffèrent ×17. **Aucun appel supplémentaire lancé** (mesure conservatrice à 3,09 €) ; la facture réelle se vérifie dans les tableaux de consommation OpenAI/Ollama.
  
  ## Vérifications exécutées
  - `receipt_consistent: true` sur les deux rapports live ; préflight `--plan` validé avant chaque lancement ; campagne factice : 14/14 paires, 0 coût.
  - Plafonds respectés par le ledger à chaque course (`stop_reason: estimated_budget_limit` attendu sur la 1ʳᵉ, 0,163/0,30 sur la dernière).
  
  **Artefacts** : `JOURNAL.md`, `run-campaign.sh`, `campaign.json`/`campaign-rest.json`, rapports `campaign-{fixture,live,live-rest}.jsonl`, reçus partiels `campaign-live-aborted{,2}.jsonl`, logs `.log`.
#6 · 06:36 · user: Met tout dans le lot : prompt et réponses des modèles, traces (y compris la tienne), journeaux, rapports; purge des clefs/mot de passe (seuls secrets) et push sur une branche que tu crééra
call bash: cd /home/work/DoubleMiroirWork/Double-Miroir && f=campaign-live-rest.jsonl && jq -c 'select(.event=="wire_reserved") | … · ✓16K
call read ×2: session://, history:// · ✓809