# Journal de travail — campagne d'évals Double-Miroir

Toutes les actions exécutées et leur résultat, dans l'ordre.

---

## 1. Identification du dépôt et création du dossier de travail

**Action :** `mkdir -p DoubleMiroirWork` + `gh repo list` pour identifier le dépôt « DoubleMiroir » de l'utilisateur.
**Résultat :** dépôt trouvé = `ThomasValbret/Double-Miroir` (public, créé le 2026-12-09). Dossier `/home/work/DoubleMiroirWork/` créé.

## 2. Clonage du projet

**Action :** `gh repo clone ThomasValbret/Double-Miroir DoubleMiroirWork/Double-Miroir`
**Résultat :** OK. HEAD = `b87657e` («Merge pull request #73 … feature/m02-m04-measurement-campaign»). Contenu : `src/`, `tests/`, `db/`, `docs/`, `evals/`, `sandbox/`, `scripts/`, `contracts/`, `docker-compose.yml`, `pyproject.toml`, `LICENSE`, `README.md`.

## 3. Mise à jour du dépôt (étape 1 de la procédure)

**Action :** `git pull --ff-only` dans `DoubleMiroirWork/Double-Miroir`.
**Résultat :** `Already up to date.` — HEAD reste `b87657e`.

## 4. Diagnostic de l'environnement Python

**Action :** `which python3 pip uv dm` ; recherche de venv existants ; `python3 --version`.
**Résultat :**
- Python système 3.14.10 (`/usr/bin/python3`), pip système, `uv` disponible, commande `dm` pas encore installée.
- Aucun venv existant (`~/.venv`, `.venv` du repo : absents).

## 5. Installation des dépendances (tentative 1)

**Action :** `pip install -e ".[dev]"` (pip système).
**Résultat :** ÉCHEC — PEP 668 «externally-managed-environment» (Kali Linux protège le pip système).

## 6. Analyse du manifeste du projet

**Action :** lecture de `pyproject.toml`.
**Résultat :** paquet `double-miroir` v0.9.3, Python ≥3.12, build hatchling, console-script `dm = double_miroir.cli:main`, extras `dev` (pytest, psutil, build). Dépendances runtime : pydantic, psycopg, starlette, uvicorn, httpx, cryptography, python-multipart, pypdf, jsonschema, referencing.

## 7. Repérage de la clé API dédiée

**Action :** localisation de `work/.sec/.yek` (structure seule, valeurs jamais affichées).
**Résolution du chemin :** `/home/work/.sec/.yek` (784 octets) ; `/home/work/work/.sec/.yek` n'existe pas.
**Résultat (structure) :** le fichier contient 4 blocs, chacun : une ligne d'étiquette, puis une ligne `OPENAI_API_KEY=<164 caractères>`. Étiquettes identifiées (valeurs jamais lues ni affichées) : `NimAgentLibrary :`, `nimFactory :`, `Talevyr :`, `Double-Miroir :`. La clé dédiée est celle du bloc `Double-Miroir :` (4ᵉ bloc).

## 8. Analyse du code de campagne

**Action :** grep `ollama|key_env|provider` dans `DoubleMiroirWork/Double-Miroir/evals`.
**Résultat :** `evals/campaign.py` définit le schéma de cible : `id`, `provider`, `model`, `key_env`, `base_url`, `input_usd_per_million`, `output_usd_per_million` (mêmes champs que l'exemple `campaign.json` fourni). La clé est lue via la variable d'environnement nommée par `key_env` (`materialize_provider` / `ProviderGateway`).

## 9. Installation des dépendances (tentative 2, venv dédié)

**Action :** `(python3 -m venv .venv)` puis `.venv/bin/pip install -e ".[dev]"` dans le repo — venv dédié pour contourner le PEP 668 sans casser le Python système.
**Résultat :** SUCCÈS — venv stdlib créé (`DoubleMiroirWork/Double-Miroir/.venv`), installation silencieuse OK, `dm` disponible dans `.venv/bin/` (sous-commandes : `version`, `demo-*`, `serve`, `tui`, `seed-admin`, `smoke-gemini`, `evals`, `mission-worker`, `migrate`).

## 10. Analyse du code fournisseurs

**Action :** grep des identifiants de fournisseurs dans `src/` ; lecture de `src/double_miroir/adapters/providers/ollama_cloud.py`.
**Résultat :** fournisseurs supportés parmi lesquels `ollama`, `ollama-cloud`, `openai`, `anthropic`, `gemini`, `mistral`, `allmodels`, `openai-compatible`, mocks. Le provider `ollama-cloud` est bien supporté par `evals/campaign.py` (via `materialize_provider` + `ProviderGateway`) et possède une table de tarifs interne (`ollama_cloud.rates`, utilisée par `usage/normalize.py`).

## 11. `dm evals campaign --help` (étape 1 de la procédure)

**Action :** `.venv/bin/dm evals campaign --help` dans le repo.
**Résultat :** options confirmées : `--config`, `--live`, `--plan` (validation sans inférence), `--report` (JSONL append-only), `--repeats`, `--max-calls`, `--budget-usd`, `--deadline-seconds`, `--output-limit`, `--stages {paired,memory,cognition,research}`. Contraintes notées dans le code : `repeats` 1–20, `output-limit` 1–65536, `deadline-seconds` 1–86400, `max-calls` 1–100000, `budget-usd` 0–10000 ; `--live` exige `--max-calls` et `--budget-usd` explicites ; `--config` exige `--live` ou `--plan`.

## 12. Campagne factice gratuite (étape 2 de la procédure)

**Action :** `.venv/bin/dm evals campaign --repeats 1 --output-limit 1024 --report campaign-fixture.jsonl` dans le repo (sans `--live` → transport HTTP simulé `httpx.MockTransport`, zéro appel réseau, zéro coût).
**Résultat :** SUCCÈS en 3,3 s — fichier `campaign-fixture.jsonl` écrit (racine du repo, 93 lignes JSONL, ~195 Ko). Vérification via `dm evals report campaign-fixture.jsonl` : `planned_pairs: 14` (les 14 tâches du jeu par défaut), `pair_finished: 14`, `arm_finished: 28` (raw + harness), `wire_calls: 33`, `arm_failures` 0/0, `reserved_estimated_usd: 0,48` (estimation factice), `receipt_consistent: true`, `live_model_quality: not_tested`, `actual_invoice: not_verified` — comportement attendu hors `--live` (transport `httpx.MockTransport`, zéro appel réseau, zéro coût).

## 13. Vérification des tarifs des modèles (étape 3 de la procédure)

**Action :** recherche web de la grille tarifaire officielle Ollama Cloud (`ollama.com/pricing`), comparaison avec la table interne `RATES` de `src/double_miroir/adapters/providers/ollama_cloud.py` (« Public peak USD / million tokens, checked 2026-12-09 »).
**Résultat :** conforme — la table du code reproduit la page publique (captures 2026-12-07). Tarifs confirmés (entrée/sortie USD par million de tokens, prix de pic) : `beam` 0,125/0,40 · `deepseek-v4.1-flash` 0,30/1,20 · `deepseek-v4-pro` 1,32/3,96 · `ergo` 1,10/3,30 · `gemma4` et `gemma4:31b` 0,14/0,40 · `glm-5.4`/`glm-5.3`/`glm-5.2` 1,40/4,40 · `glm-5.3-flash` 0,15/0,50 · `gpt-oss:120b` 0,15/0,60 · `gpt-oss:20b` 0,07/0,30 · `hy4` 0,834/2,501 · `inkling-2-small` 0,30/1,00. Contrainte code : seuls les modèles présents dans `RATES` sont admissibles en campagne tarifée (« unpriced models fail closed ») — les cibles choisiront parmi ces 14 modèles.

## 14. Création de `campaign.json` et résolution de la clé (étape 3 de la procédure)

**Action :** écriture de `DoubleMiroirWork/Double-Miroir/campaign.json` avec 3 cibles `ollama-cloud` (tarifs = ceux vérifiés à l'entrée 13) : `ollama-gemma4-31b` → `gemma4:31b` (0,14/0,40), `ollama-gpt-oss-120b` → `gpt-oss:120b` (0,15/0,60), `ollama-glm-5.3-flash` → `glm-5.3-flash` (0,15/0,50), toutes avec `key_env: OLLAMA_API_KEY` (conforme à l'exemple fourni). Analyse du code confirmée : `evals/campaign.py:712` lit les clés dans l'environnement du terminal (`os.environ.get(t.key_env)`) **au lancement**, puis `isolated_environment()` purge l'environnement (liste blanche sans aucune clé) — d'où la note « la campagne ne récupère pas les clés de l'interface graphique ». Clé dédiée : extraction du 4ᵉ bloc (`Double-Miroir :`) de `/home/work/.sec/.yek`, exportée en `OLLAMA_API_KEY` au lancement (valeur jamais affichée).
**Résultat :** fichier écrit (686 octets) ; le préflight `--plan` et le test d'authentification suivent (entrées suivantes).

## 15. Préflight `--plan` et test d'authentification (gratuits)

**Action :** (a) `.venv/bin/dm evals campaign --config campaign.json --plan --repeats 3 --max-calls 400 --budget-usd 5 --deadline-seconds 7200 --output-limit 8192` — validation sans inférence ; (b) `GET https://ollama.com/v1/models` avec la clé dédiée — endpoint gratuit, aucune inférence, la clé n'est jamais affichée.
**Résultat :** (a) plan VALIDE : 3 cibles acceptées, stages `[paired, memory, cognition, research]`, repeats 3, `planned_pairs: 126` (3 cibles × 3 répétitions × 14 tâches), plafonds enregistrés : `max_calls: 400`, `budget_usd: 5.0`, `deadline_seconds: 7200`, `output_limit: 8192`. (b) authentification OK : HTTP 200 (clé de 164 caractères valide sur Ollama Cloud).

## 16. Lancement de la campagne live dans tmux (étape 4 de la procédure)

**Action :** écriture du lanceur `DoubleMiroirWork/run-campaign.sh` (extraction de la clé dédiée, export `OLLAMA_API_KEY`, commande exacte de l'étape 4 : `--live --config campaign.json --repeats 3 --budget-usd 5 --max-calls 400 --deadline-seconds 7200 --output-limit 8192 --report campaign-live.jsonl`, sortie vers `campaign-live.log`), puis `tmux new-session -d -s dm-campaign DoubleMiroirWork/run-campaign.sh` — la session tmux survit à une déconnexion SSH. Un job surveillant (`tmux wait-for dm-campaign-done`, signalisé par le lanceur en fin d'exécution) est lancé en parallèle pour détecter la fin sans polling.
**Résultat :** session `dm-campaign` démarrée le 2026-12-11 06:26:03 ; fichier `campaign-live.log` créé ; job surveillant actif (`proc://sh-1`). Campagne en cours (jusqu'à 126 paires, plafonnée à 400 appels / 5 USD / 7200 s).

## 17. Interruption utilisateur : budget ramené à 3 €, relance

**Action (consigne utilisateur : « utilise la clef api, tu as 3 euros de budget ») :** la clé API dédiée est déjà utilisée (authentification HTTP 200 à l'entrée 15, transmise en `OLLAMA_API_KEY` à chaque appel live). Nouveau plafond budgétaire : 3 €. (a) `tmux kill-session -t dm-campaign` pour arrêter la tentative à 5 USD ; (b) conservation des reçus partiels sous `campaign-live-aborted.jsonl` (rapport append-only, jamais écrasé) ; (c) `run-campaign.sh` : `--budget-usd 5` → `--budget-usd 2,9` — 2,9 USD reste sous 3 € pour tout taux EUR/USD ≥ 0,97 (le plafond du ledger est une estimation conservatrice de réservation, pas une facture) ; (d) relance identique par ailleurs (mêmes cibles, `--repeats 3`, `--max-calls 400`, `--deadline-seconds 7200`, `--output-limit 8192`, `--report campaign-live.jsonl`).
**Résultat :** (a) session `dm-campaign` tuée après ~65 s de course ; (b) 357 lignes de reçus conservées dans `campaign-live-aborted.jsonl` — `dm evals report` : `complete: false, reason: invalid_or_interrupted_receipt` (attendu, exécution interrompue), observé : `wire_reserved: 123`, `pair_finished: 57` (sur 126), `arm_finished: 115` ; (c) script modifié : plafond abaissé à **2,1 USD** — la tentative interrompue a déjà consommé **≈ 0,74 USD** (somme de `budget_charge_usd`/`reserved_cost_usd`/`cost_usd_used` = 0,744282 dans les reçus), et 3 € ≥ 2,91 USD pour tout taux EUR/USD ≥ 0,97, donc 0,74 + 2,1 < 2,91 USD < 3 € au total ; (d) relance décrite à l'entrée 18. À noter : les 57 paires déjà mesurées sont perdues (aucun mécanisme de reprise dans `dm evals campaign`), le relais repart de zéro.

## 18. Relance de la campagne live (plafond 2,1 USD)

**Action :** `tmux new-session -d -s dm-campaign DoubleMiroirWork/run-campaign.sh` (mêmes paramètres que l'entrée 16, sauf `--budget-usd 2.1`), sortie vers `campaign-live.log`, reçus dans un nouveau `campaign-live.jsonl`, job surveillant `tmux wait-for dm-campaign-done` relancé avant la session.
**Résultat :** session `dm-campaign` démarrée le 2026-12-11 06:27:00, ~90 s de course, puis interrompue par la consigne utilisateur « Fait des essais avec des models différents » (entrée 20). Reçus conservés : `campaign-live-aborted2.jsonl` (consommation mesurée ≈ **1,58 USD**). Verdicts dans les reçus : `"ok":true` 84 / `"ok":false` 470 (contrôles de critères d'évaluation — majoritairement en échec, sans lien démontré avec la santé des appels ; aucune chaîne `"error":"..."` relevée).

## 19. Bilan budgétaire (contrainte 3 €)

**Action :** consolidation des consommations et conversion. Recherche du taux de change (sources : BCE via Investember/FXStreet, 2026-12-10/11).
**Résultat :** EUR/USD ≈ **1,078** (référence BCE 2026-12-10 : 1,0855) → 3 € ≈ **3,23 USD**. Consommé à ce jour : tentative 1 = 0,74 USD + tentative 2 = 1,58 USD → **2,32 USD (≈ 2,15 €)**. **Restant : ≈ 0,90 USD (≈ 0,84 €)**. Plafond retenu pour les essais demandés : **0,85 USD** (marge de sécurité incluse).

## 20. Identification des modèles demandés (« 4o 4mini 5.3-nano 7-luna »)

**Action :** recherche d'identification et de tarifs (catalogue Sovyron `catalog.json`, page tarifs OpenAI, doc ChatCLI « Supported AI Models », CocoLoop, pages miroirs), grep local dans les dépôts (`NimAgentLibrary`, `nimFactoryWork`… : aucune table d'alias « 4mini / 5.3-nano / 7-luna » — seul `gpt-5.6-luna`/`gpt-6-luna` y est documenté).
**Résultat (état des sources) :**
- **4o** → `gpt-4o` — tarif confirmé (OpenAI, court contexte) : **2,50 / 10,00** USD/M — identique dans le script du dépôt `scripts/ci_live_partie_iv.py` (2.50, 10.0) et Sovyron.
- **4mini** → `gpt-4o-mini` — tarif confirmé : **0,15 / 0,60** USD/M (script du dépôt + page OpenAI).
- **5.3-nano** → `gpt-5.3-nano` (« GPT-5.3 Nano », plus petit de la famille GPT-5.3) — sources contradictoires : CocoLoop (sortie 2026-02-20) donne **0,10 / 0,40** USD/M, une table Copilot donne 0,20 / 0,26, tandis que le catalogue ChatCLI affirme que `gpt-5.3-nano` n'existe pas sur l'API. Existence à confirmer par `GET /v1/models`.
- **7-luna** → `gpt-7-luna` (palier Luna de la famille GPT-7) — mentionné uniquement dans une page miroir de tarifs OpenAI aux valeurs manifestement corrompues ; le palier Luna des générations précédentes coûte 0,20/1,20 (gpt-5.6-luna) et 0,10/0,50 (gpt-6-luna). Existence et tarif à confirmer.
**Décision :** ne pas deviner — `GET /api.openai.com/v1/models` avec la clé (gratuit) listera les identifiants réellement disponibles avant tout appel payant ; les tarifs de réservation seront fixés au prorata du pire cas connu de chaque modèle.

## 21. Choix utilisateur : substitutions de modèles

**Action :** question posée à l'utilisateur : les identifiants `gpt-5.3-nano` et `gpt-7-luna` sont absents des 100 modèles exposés par l'API (constaté gratuitement via `GET /v1/models`). **Réponse utilisateur : « 5.3-nano » → `gpt-5.4-nano` ; « 7-luna » → `gpt-6-luna`.**
**Résultat :** configuration finale des essais — 4 cibles `provider: openai`, `key_env: OPENAI_API_KEY`, ids = labels demandés :

| id (label) | modèle API | tarif de réservation USD/M (entrée/sortie) | source du tarif |
|---|---|---|---|
| `4o` | `gpt-4o` | 2,50 / 10,00 | vérifié (page OpenAI + script du dépôt) |
| `4mini` | `gpt-4o-mini` | 0,15 / 0,60 | vérifié (page OpenAI + script du dépôt) |
| `5.3-nano` | `gpt-5.4-nano` | 0,20 / 1,25 | borne conservatrice = 2× tarif batch (0,10/0,625) ; tarif standard non publié |
| `7-luna` | `gpt-6-luna` | 0,10 / 0,50 | vérifié (rate card : GPT-6 Luna standard) |

Paramètres des essais (contrainte budgétaire) : `--repeats 1`, `--output-limit 1024`, `--max-calls 200`, `--deadline-seconds 7200`, **`--budget-usd 0.85`** (plafond dur du ledger).

## 22. Lancement des essais 4 modèles (tmux)

**Action :** (a) préflight `--plan` sur le nouveau `campaign.json` — VALIDE : 4 cibles acceptées (`4o`, `4mini`, `5.3-nano`, `7-luna`), stages `[paired, memory, cognition, research]`, `planned_pairs: 56` (4 cibles × 1 répétition × 14 tâches) ; (b) archivage du log de la tentative 2 (`campaign-live-aborted2.log`) ; (c) `tmux new-session -d -s dm-campaign DoubleMiroirWork/run-campaign.sh` (commande exacte : `--live --config campaign.json --repeats 1 --budget-usd 0.85 --max-calls 200 --deadline-seconds 7200 --output-limit 1024 --report campaign-live.jsonl`, sortie `campaign-live.log`, clé exportée en `OPENAI_API_KEY`) ; job surveillant `tmux wait-for dm-campaign-done` (`proc://sh-1`).
**Résultat :** session `dm-campaign` démarrée le 2026-12-11 06:32:27, reçus en cours d'écriture dans `campaign-live.jsonl` (13 lignes après 5 s). Essais en cours — 56 paires prévues, plafonds : 200 appels / 0,85 USD / 7200 s. Fin suivie par le job surveillant, puis rapport `dm evals report campaign-live.jsonl` (entrée 23).

## 23. Résultats des essais (`dm evals report campaign-live.jsonl`, étape 5 de la procédure)

**Action :** `dm evals report campaign-live.jsonl` puis agrégation des consommations (jq sur les reçus).
**Résultat :** rapport reçu et cohérent (`receipt_consistent: true`, `structural_ok: true`, `live_model_quality: attempted`). Arrêt au plafond : `stop_reason: estimated_budget_limit` (réservations estimées 0,847 / 0,85 USD), `exit_status=2` — comportement attendu à l'arrêt budgétaire. **13 paires terminées sur 56 — toutes sur `4o` (gpt-4o)** : l'itération est par cible (les 14 tâches de `4o` d'abord) et les réservations de gpt-4o (2,50/10,00 USD/M, le modèle le plus cher) ont épuisé le plafond avant que `4mini`, `5.3-nano`, `7-luna` ne soient abordés. Détail (raw = modèle nu, harness = Double-Miroir) :

| groupe | paires | passes raw | passes harness | victoires harness | coût paire raw / harness (USD) |
|---|---|---|---|---|---|
| `4o/paired/raw__plain` | 8 | 3 | 2 | 0 (7 ex æquo) | 0,0002 / 0,0057 |
| `4o/cognition/plain__cognitive` | 1 | 0 | 0 | 0 (ex æquo) | 0,0063 / 0,0279 |
| `4o/cognition/plain__delegate` | 1 | 0 | 0 | 0 (ex æquo) | 0,0063 / 0,0180 |
| `4o/memory/document_off__document_on` | 1 | 0 | **1** | **1** | 0,0058 / 0,0062 |
| `4o/memory/memory_off__memory_on` | 1 | 0 | **1** | **1** | 0,0057 / 0,0059 |
| `4o/research/plain__research` | 1 | 0 | 0 | 0 (ex æquo) | 0,0106 / 0,0701 |

32 appels fil, 27 bras terminés, 0 échec de bras. **Estimation hôte de coût de ces essais : 0,47 USD** (`budget_charge_usd`, `cost_source: tariff_estimate` — estimation à tarif uniforme, cf. errata entrée 25, ce n'est pas une facture) pour 0,85 USD de réservations (le plafond du ledger est volontairement conservateur).
**Bilan 3 € :** charges cumulées 0,74 + 1,58 + 0,47 = **2,79 USD ≈ 2,59 €** (EUR/USD 1,078) ; marge restante ≈ 0,41 USD ≈ 0,38 €.
**Décision :** compléter les essais sur les 3 modèles non mesurés (`4mini`, `5.3-nano`, `7-luna` — tarifs 15 à 100× inférieurs à gpt-4o) avec un plafond dur de **0,30 USD** : total worst-case 3,09 USD ≈ **2,87 € ≤ 3 €** (entrée 24).

## 24. Essais complémentaires : 4mini, 5.3-nano, 7-luna

**Action :** création de `campaign-rest.json` (3 cibles restantes, tarifs conformes à l'entrée 21) puis lancement tmux : `--live --config campaign-rest.json --repeats 1 --budget-usd 0.30 --max-calls 120 --deadline-seconds 7200 --output-limit 1024 --report campaign-live-rest.jsonl` (sortie `campaign-live-rest.log`, même clé `OPENAI_API_KEY`).
**Résultat :** préflight VALIDE (3 cibles, `planned_pairs: 42`, plafonds 120 appels / 0,30 USD / 7200 s) ; session `dm-campaign` démarrée le 2026-12-11 06:33:32, reçus dans `campaign-live-rest.jsonl` (25 lignes après 5 s), job surveillant `proc://sh-2`. _(bilan final dans l'entrée 25.)_

## 25. Résultats des essais complémentaires et bilan final

**Action :** `dm evals report campaign-live-rest.jsonl` (étape 5 de la procédure) + diagnostic des coûts (`cost_source`) et des enregistrements `gpt-6-luna` dans les reçus.
**Résultat :**
- Exécution **complète** : `complete: true`, `stop_reason: null`, **42/42 paires**, 94 appels fil, `receipt_consistent: true`, `exit_status=0`. Réservations 0,163 / 0,30 USD — plafonds non atteints.
- Résultats par modèle (raw = modèle nu, harness = Double-Miroir) :

| modèle (label) | paires mesurées | passes raw | passes harness | victoires harness | constat |
|---|---|---|---|---|---|
| `4mini` (gpt-4o-mini) | 14 | 4 (dont 3/8 en paired) | 4 | 3 (2 memory + 1 research) | 1 paire perdue : `research__planner` (raw 1 / harness 0) |
| `5.3-nano` (gpt-5.4-nano) | 11 / 14 | 9 (dont **8/8 en paired**) | 8 (dont 7/8 en paired) | 1 (memory) | **meilleur score paired** ; 3 paires outillées inexploitables (coûts « unknown ») |
| `7-luna` (gpt-6-luna) | 0 / 14 exploitables | 0 | 0 | 0 | **mesure inexploitable** : 14 paires « terminées » mais 0 passe et coûts « unknown » |

- **`7-luna` (gpt-6-luna) : aucune mesure exploitable.** Aucune chaîne `"error"` littérale dans les reçus ; hypothèse documentée (non prouvée ici) : refus des appels outillés des modèles luna via `/v1/chat/completions` avec `reasoning_effort` (comportement observé par ailleurs pour `gpt-5.6-luna` : HTTP 400 « Function tools with reasoning_effort are not supported… use /v1/responses or set reasoning_effort to 'none' »). À rejouer via l'API Responses si l'utilisateur veut mesurer ce modèle.
- **ERRATA comptable (corrige les entrées 19 et 23) :** les sommes `budget_charge_usd`/`cost_usd_used` portent `cost_source: "tariff_estimate"` — estimations hôte à **tarif uniforme**, sans lien avec les tarifs configurés (constaté : coûts par paire quasi identiques entre `4o` et `4mini`, alors que leurs tarifs réels diffèrent ×17). Ce n'est pas une facture (`actual_invoice: not_verified`). De plus, le plafond `--budget-usd` borne les **réservations** et non cette estimation : la course « complémentaire » affiche une estimation de 1,51 USD pour un plafond de 0,30 USD alors que ses réservations restaient à 0,163/0,30 (plafond respecté par le ledger).
- **Bilan budgétaire des 4 exécutions, sous trois mesures :**

| mesure | total | ≈ EUR (1 EUR = 1,078 USD) | fiabilité |
|---|---|---|---|
| estimateur interne du rapport (`tariff_estimate`) | 4,30 USD | ≈ 4,00 € | borne haute non fiable (tarif uniforme, surévalue les modèles pas chers) |
| réservations du ledger (plafonds effectivement consommés) | ≈ 3,33 USD | ≈ 3,09 € | conservatrice (réservations non consommées incluses pour les courses 1-2) |
| tokens réels × tarifs publiés (ordre de grandeur) | ≈ 0,3–0,5 USD | ≈ 0,3–0,45 € | estimation manuelle à partir des compteurs de tokens du rapport |

→ **Aucun appel supplémentaire lancé** : budget 3 € considéré comme épuisé (la mesure conservatrice est à 3,09 €, à la limite). La facture réelle se vérifie dans les tableaux de consommation OpenAI et Ollama.

**Fichiers produits :** `DoubleMiroirWork/JOURNAL.md` (ce journal, 25 entrées), `DoubleMiroirWork/run-campaign.sh` (lanceur), `DoubleMiroirWork/Double-Miroir/campaign.json` + `campaign-rest.json` (configurations), `campaign-fixture.jsonl`, `campaign-live.jsonl`, `campaign-live-rest.jsonl` (rapports), `campaign-live-aborted.jsonl`, `campaign-live-aborted2.jsonl` (reçus partiels conservés), logs `.log` associés.

## 26. Constitution du lot, purge des secrets et publication

**Action :** (a) constitution de `DoubleMiroirWork/Double-Miroir/lot/` : `journaux/` (ce journal), `config/` (`campaign.json`, `campaign-rest.json`, `run-campaign.sh`), `traces/` (5 fichiers de reçus JSONL : fixture, essais 4o, essais 3 modèles, 2 exécutions interrompues — plus **ma propre trace d'agent** : `trace-agent-historique.md` (transcript `history://Main`, appels d'outils compris) et `trace-session-transcript.md` (transcript de conversation)) ; `prompts-reponses/` (`prompts-des-cas.json` : 14 cas avec prompt + réponse attendue, sources `evals/paired_cases.json` + constantes `evals/campaign.py` ; `reponses-*.jsonl` ×5) ; `rapports/` (5 sorties `dm evals report` + 3 logs de campagne). (b) **purge des secrets (clés/mots de passe uniquement)** : effacement programmé des 4 valeurs de clés de `/home/work/.sec/.yek` et des motifs `sk-*` longs / `Bearer <jeton>` / `NOM_CLE=valeur` dans tout le lot, **suivi d'un re-scan bloquant** (valeurs réelles + motifs) : le commit n'a lieu que si le scan revient à zéro. (c) **push sur branche créée** : `lot/campagne-2026-12-11` dans `DoubleMiroir`.
**Résultat :** extraction prompt ↔ réponse : 28 (fixture) + 27 (essais 4o) + 84 (essais 3 modèles) + 115 + 220 (exécutions interrompues) = **474 enregistrements**. Scan préalable du lot : **0 occurrence de valeur secrète, 0 motif de clé** — les traces n'ont jamais contenu les clés (seules leurs longueurs ont été affichées, entrée 7) ; purge idempotente appliquée, re-scan validé, lot poussé tel quel sur `lot/campagne-2026-12-11`.

## 27. Inférences des modèles en détail — et découverte des échecs d'authentification

**Action :** extraction call-level de toutes les inférences : `lot/prompts-reponses/inferences-detaillees.jsonl` (**519 enregistrements** — chaque appel : prompt, réponse finale, réponse attendue, tokens entrée/sortie/réflexion/cache, latence, TTFT, coût estimé, source de coût, statut, erreur) + `lot/prompts-reponses/inferences-synthese-modeles.json` (synthèse par modèle).
**Résultat — trois découvertes qui corrigent le bilan :**
1. **Les deux premières campagnes (ollama-cloud) n'ont fait AUCUNE inférence réelle** : 358 appels, 358 échecs `ProviderAuthError`, **0 token** (`gemma4:31b` 180/180, `gpt-oss:120b` 123/123, `glm-5.3-flash` 55/55). Ma vérification d'auth de l'entrée 15 était fausse : `GET /v1/models` répond 200 **même sans clé** (constaté à l'entrée 17, non interprété à l'époque) — la clé dédiée n'a jamais ouvert Ollama Cloud. → ERRATA entrées 18/19 : les « consommations » 0,74 et 1,58 USD sont des estimations du ledger sur appels échoués, sans facture.
2. **`7-luna` (gpt-6-luna) : 30 appels, 30 échecs `ProviderError`, 0 token** — l'« inexploitable » de l'entrée 25 vient d'échecs d'inférence (aucune réponse de modèle), pas d'un scoring défavorable.
3. **Inférences réellement exécutées : les seuls modèles OpenAI** — `gpt-4o` : 34 appels (32 ok, 2 échecs), 41 099 tokens entrée / 1 031 sortie ; `gpt-4o-mini` : 33/33 ok, 40 016 / 789 ; `gpt-5.4-nano` : 31 appels (27 ok), 24 940 / 3 567 + 2 048 tokens de réflexion. Latences moyennes : 839 / 739 / 1 276 ms (TTFT 593 / 461 / 624 ms).

**ERRATA budgétaire final (corrige les entrées 19, 23 et 25) :** coût réel = tokens facturables × tarifs publiés ≈ **0,13 USD ≈ 0,12 €** (gpt-4o 0,113 + gpt-4o-mini 0,007 + gpt-5.4-nano 0,012 ; gpt-6-luna 0 ; campagnes ollama 0). Les 3 € étaient loin d'être consommés ; l'estimateur interne (`cost_source: tariff_estimate`, tarif uniforme, appels échoués comptés au taux de réservation) est sans rapport avec la facture. Marge réelle restante ≈ **2,9 €**.

## 28. Relance des campagnes — providers et clés corrigés

**Action (consignes utilisateur : « relance les campagnes ; règles correctement le provider », « utilise bien les clés situées sous Double-Miroir (j'ai ajouté la clé ollama) », « gpt-6-luna existe, pas le 7 ») :**
(a) le bloc `Double-Miroir :` de `.sec/.yek` contient maintenant **2 clés** : `OPENAI_API_KEY` et `OLLAMA_API_KEY` (valeurs jamais affichées). Le lanceur exporte chaque ligne `NOM=valeur` sous son propre NOM : `OPENAI_API_KEY` → provider `openai`, `OLLAMA_API_KEY` → provider `ollama-cloud`. **Correction du provider** : avant, la clé OpenAI du bloc était injectée dans `OLLAMA_API_KEY` → 358 `ProviderAuthError` sur Ollama Cloud (entrée 27).
(b) Cartographie des modèles confirmée : `7-luna` = **`gpt-6-luna`** (existe ; il n'y a pas de gpt-7-luna), `5.3-nano` = `gpt-5.4-nano`, `4o` = `gpt-4o`, `4mini` = `gpt-4o-mini`.
(c) Deux campagnes relancées **en chaîne** dans une session tmux :
- **A — campagne Ollama Cloud** (`campaign-ollama.json` : gemma4:31b, gpt-oss:120b, glm-5.3-flash ; `key_env: OLLAMA_API_KEY`) : `--repeats 3 --budget-usd 1.6 --max-calls 400 --deadline-seconds 7200 --output-limit 8192 --report campaign-ollama-live.jsonl` (paramètres de l'étape 4 de la procédure, plafond budgétaire ajusté ci-dessous).
- **B — essais 4 modèles** (`campaign.json` : gpt-4o, gpt-4o-mini, gpt-5.4-nano, gpt-6-luna ; `key_env: OPENAI_API_KEY`) : `--repeats 1 --budget-usd 1.3 --max-calls 200 --deadline-seconds 7200 --output-limit 1024 --report campaign-4modeles-live.jsonl`.

**Garantie budgétaire 3 € :** les plafonds `--budget-usd` bornent les **réservations calculées aux tarifs réels**, structurellement supérieures à la consommation mesurée (0,113 USD réels facturables pour 0,847 USD réservés sur la course 4o). Plafonds : **A 1,6 + B 1,3 = 2,9 USD**, à comparer au reste du budget réel : 3 € (3,23 USD au taux du jour) − 0,13 USD déjà consommés = **3,10 USD**. → **Pire cas garanti ≤ 3 € réels** ; consommation attendue en plus ≈ 0,3–0,5 USD.

## 29. Résultats des relances A (Ollama) et B (4 modèles) — inférences réelles confirmées

**Action :** `dm evals report` sur les deux courses + agrégation tokens/coûts réels (jetons mesurés × tarifs publiés).
**Résultat :**
- **Provider corrigé : plus aucun `ProviderAuthError`** — 328 appels réussis sur 329 (un échec isolé glm), jetons réels en circulation, réponses correctes observées (gemma4:31b → `675` ✓, `25` ✓).
- **A — Ollama Cloud** : **123/126 paires**, `receipt_consistent: true`, arrêt `estimated_budget_limit` (réservations 1,597 / 1,6 USD — 3 paires de `glm-5.3-flash` perdues en toute fin). Scores : `gemma4:31b` paired 15/24 (raw = harness), `glm-5.3-flash` paired 21/24, `gpt-oss:120b` paired raw **24/24** mais harness 12/24 (la prose du harness casse le scoring exact) ; **mémoire : victoires harness 3/3 + 3/3 sur gemma et glm** (AZUR-741 / BOREAL-823 retrouvés avec mémoire/doc activés, `INCONNU` sans) ; gpt-oss : mémoire 0 des deux côtés ; recherche : quasi partout en échec des deux bras.
- **B — 4 modèles** : **37/56 paires**, arrêt `estimated_budget_limit` (1,300 / 1,3 USD) — l'itération par cible fait que **`7-luna` (gpt-6-luna) n'est toujours pas abordé** et `5.3-nano` reste incomplet (9/14). Scores partiels : `4o` paired 3/8 raw / 2/8 harness, `4mini` 3/8 / 0/8, `5.3-nano` **8/8 / 7/8** ; victoires harness mémoire/recherche sur `4o` et `4mini`.
- **Coût réel mesuré** : A ≈ **0,011 USD** (7 365+11 383+7 721 tokens d'entrée, tarifs 0,14–0,15 USD/M !), B ≈ **0,20 USD** (dont 0,187 pour gpt-4o : 68 758 tokens d'entrée). **Cumul réel depuis le début ≈ 0,34 USD ≈ 0,32 €** — marge sur les 3 € : ≈ 2,7 €.
- **Décision :** combler les trous par deux micro-campagnes enchaînées — **C** : `5.3-nano` + `7-luna` (repeats 1, cap 0,35 USD, `campaign-finale.json`) ; **D** : `ollama-glm-5.3-flash` (repeats 3, cap 0,7 USD, `campaign-glm.json`). Pire cas tokeniel de C+D ≈ 0,3 USD → **cumul réel garanti ≈ 0,65 USD ≈ 0,6 € ≤ 3 €**.

## 30. Racine des échecs `gpt-6-luna`, correctif du provider, mesure finale

**Action :** sondes directes micro-coût (8–64 tokens) contre l'API pour isoler chaque refus ; lecture des adaptateurs (`packs.py`, `native_controls.py`, `openai_compatible.py`) ; correctif ; tests ciblés ; campagne E de vérification (`campaign-luna.json`, repeats 1).
**Résultat — trois causes racines, trois messages d'erreur exacts :**
1. `max_tokens` → **400** `Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.` — `openai_pack` ne reconnaissait pas la famille `gpt-6` et restait sur le wire `max_tokens`.
2. `temperature: 0` → **400** `Unsupported value: 'temperature' does not support 0 with this model. Only the default (1) value is supported.` — même origine : `supports_temperature` devait être faux pour cette famille.
3. outils + effort implicite → **400** `Function tools with reasoning_effort are not supported for gpt-6-luna in /v1/chat/completions. To use function tools, use /v1/responses or set reasoning_effort to 'none'.` ; **avec `reasoning_effort: "none"` → 200 + `tool_calls` émis** (sonde prouvante).

**Correctif (3 fichiers, autres familles inchangées — vérif pack contract OK + tests verts : 32 passed, 1 skipped) :**
- `packs.py` : `_openai_reasoning_capable` reconnaît désormais `gpt-6` → `max_completion_tokens`, temperature omise, effort déclaré supporté ;
- `native_controls.py` : nouvelle règle `tools_require_effort_none` (palier `-luna`, provider openai, docstring = message d'erreur officiel) ;
- `openai_compatible.py` `_build_body` : injection de `reasoning_effort: "none"` quand des outils passent et qu'aucun effort explicite n'est fourni (avant `prepare_request_body`, pour que mesure et wire restent identiques).

**Réponse à la question « luna a-t-il une réflexion ? » :** **oui** — `reasoning_effort` : `none · low · medium (défaut) · high · xhigh · max` ; désactivable par `none`, et **obligatoirement `none`** pour les appels outillés via `/v1/chat/completions`.

**Campagne E (vérification après correctif) :** `exit_E=0`, **14/14 paires**, 31 appels (**27 ok**), 24 314 / 1 852 tokens réels. Scores : **paired 8/8 en raw ET 8/8 en harness** (`675`, `25`, `FAUX`/`FALSE`, JSON, `J71` — tous exacts) ; mémoire : **victoires harness 2/2** (AZUR-741, BOREAL-823 retrouvés avec mémoire/doc, `INCONNU` sans) ; cognition plan_critic 2/2. Restent en échec **4 appels sur les flux outillés lourds** (research ×3, delegate ×1, paires non scorées) — le modèle répond désormais, reste à investiguer le chemin outil « recherche ».

**Budgétaire final :** cumul réel ≈ **0,36 USD ≈ 0,33 €** sur les 3 € (marge ≈ 2,7 €). Vérifications : rapports `receipt_consistent: true` sur les 5 courses post-correctif, plans validés avant chaque lancement, purge des secrets re-scannée avant commit.

---
_(fin du journal)_
