<img src="https://raw.githubusercontent.com/ThomasValbret/ThomasValbret/4230ac3aebfb220a2c186a7b709fa870a9024b19/images/Double-Miroir.webp" width="100%" alt="Deux miroirs et un ruban rouge">

# Double-Miroir

[Installation](#installateur-graphique-windows-et-linux) · [Connexions](#connexions-facultatives) · [API](#api-utile)

Durable **agentic execution** platform (Python modular monolith) with a single ReAct chat harness, HTTP providers, hybrid memory retrieval, deterministic attachments, and a local TLS UI.

## Installateur graphique (Windows et Linux)

Voir [Installation et maintenance](docs/desktop_installer.md) et [qualification distribution / mise à niveau](docs/consolidation-d-distribution.md). Le gestionnaire
natif embarque le code du commit, uv et Pixi, installe Python 3.12 et les dépendances
dans un répertoire privé, démarre une base PostgreSQL persistante et le serveur HTTPS.
Installation Docker/WSL automatisée sur consentement ; secours PostgreSQL privé
sans Docker ni privilèges système ou base externe dédiée. Aucun basculement
sur une base vide après la première écriture possible. Adresse et port configurables,
arrêt/kill, Docteur, réparation et désinstallation avec conservation des données
par défaut. Builds Windows x64, Linux x64 et ARM64 dans le workflow
`Desktop installers`. L'exécution isolée de code sur Windows natif reste
désactivée jusqu'à un backend qualifié (pas de fallback non confiné).

Le paquet console `Double-Miroir-Console-*` fournit un parcours sans GUI : `/install`, `/doctor`, `/repair`, `/upgrade`, `/chat`. Pour un serveur déjà installé, `dm tui --url https://127.0.0.1:8443 --ca <certificat>` ouvre le chat texte authentifié (configurations et artefacts partagés avec le web).

## Install clef en main (ancien script Linux, développement)

```bash
chmod +x scripts/install.sh scripts/init_db.sh
./scripts/install.sh
```

Ce script :

1. crée un venv et installe les deps ;
2. copie `.env.example` → `.env` si besoin ;
3. utilise le `DATABASE_URL` explicite (PostgreSQL natif/externe), ou démarre PostgreSQL via Docker Compose en mode auto sans DSN ;
4. applique `db/migrations/*.sql` (`dm migrate`) ;
5. initialise un administrateur sans mot de passe par défaut (`dm seed-admin`) ; un compte administrateur existant est conservé ;
6. génère un certificat TLS local ;
7. démarre `dm serve --tls` (UI sur HTTPS).

Sans Docker, configurez PostgreSQL natif et exportez son DSN avant le lancement. Le script refuse de démarrer si la base est indisponible : aucun repli volatil implicite. Une variable `DATABASE_URL` exportée non vide est prioritaire sur `.env`.

Sur Debian/Ubuntu, pour une nouvelle base locale dédiée (ne pas recréer une base existante) :

```bash
sudo apt install postgresql
sudo service postgresql start
sudo -u postgres createuser "$USER"
sudo -u postgres createdb -O "$USER" double_miroir
export DATABASE_URL=postgresql:///double_miroir
./scripts/install.sh
```

Pour une ancienne installation Docker dont `.env` contient le DSN par défaut, utilisez `DM_INSTALL_DB_MODE=docker ./scripts/install.sh`. Un DSN personnalisé ne peut pas être remplacé par le mode Docker.

Pour une installation non interactive, fournir `DM_ADMIN_PASSWORD` via l'environnement. Les relances ne changent pas le mot de passe d'un administrateur existant. Sauvegarder la base et `.dm-data/fernet.key` ensemble (ou conserver la valeur de `DM_FERNET_KEY`) : une clé manquante ou incompatible avec les connexions chiffrées bloque le démarrage.

### Manuel

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
docker compose up -d db
export DATABASE_URL=postgresql://double_miroir:double_miroir@localhost:5432/double_miroir
dm migrate
dm seed-admin --email admin@localhost  # prompt initial masqué (12 caractères minimum)
openssl req -x509 -newkey rsa:2048 -nodes -keyout .dm-data/certs/key.pem \
  -out .dm-data/certs/cert.pem -days 365 -subj '/CN=localhost'
dm serve --host 127.0.0.1 --port 8443 --tls \
  --ssl-certfile .dm-data/certs/cert.pem --ssl-keyfile .dm-data/certs/key.pem
```

Demos / tests :

```bash
dm demo-run && dm demo-chat && dm demo-read && dm demo-exec
dm demo-memory && dm demo-research && dm demo-ops
dm smoke-gemini   # utilise GEMINI_API_KEY / GOOGLE_API_KEY de l'env (jamais loggée)
pytest -q         # sans DATABASE_URL : tests PG skippés
```

### CI (Partie IV)

Si les runners GitHub Actions sont indisponibles, voir [qualification locale reproductible](docs/local_qualification.md) : suite sans DB ou parcours Linux avec PostgreSQL jetable, Chromium et Bubblewrap, reçu JSONL lié au commit. Aucun accès à la base personnelle ni appel payant demandé.

Jobs distincts dans `.github/workflows/ci.yml` :

| Job | Rôle |
| --- | --- |
| `unit` | pytest sans DB + démos CLI |
| `postgres` | pgvector:pg16 + `dm migrate` + recettes durables (`DM_REQUIRE_DATABASE=1`) |
| `transport` | A/B loopback + adaptateurs ; `NO_PROXY` / proxies vides |
| `chromium` | surfaces HTTP produit (TestClient) ; dump-dom si chrome installé, sinon documenté |
| `effects` | isolation, `host.command`, Unicode, cancel |
| `cost` | témoin 8 tours + CallPort + mémoire/corpus |
| `live-smokes` | Gemini/OpenAI optionnels, `continue-on-error`, budget déclaré ≤ €1 |

Contre-audit final : voir la matrice fe95f51 → tip `main` dans le Project store (`docs/contre-audit-matrice-realign-final.md`).

## Connexions facultatives

Aucune connexion live n’est obligatoire au démarrage. Zéro connexion : l’UI ouvre Réglages (roue ⚙) pour en ajouter une. Une seule connexion suffit pour chatter. Les variables d’environnement restent un bootstrap optionnel.

| Provider | Variables (optionnelles) | Pack (auto à la sélection) |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `openai-tools` + adaptation prompts OpenAI |
| Anthropic | `ANTHROPIC_API_KEY` | `anthropic-tools` (Messages API) |
| Mistral | `MISTRAL_API_KEY` | `mistral-tools` (wire OpenAI-shaped) |
| OpenAI-compatible | `OPENAI_COMPAT_BASE_URL` + `OPENAI_COMPAT_API_KEY` | base configurable `openai-tools` |
| Ollama (local) | `OLLAMA_ENABLED=1` / `OLLAMA_BASE_URL` | `ollama-tools` |
| Gemini | `GEMINI_API_KEY` / `GOOGLE_API_KEY` | `gemini-tools` |

Secrets : stockés côté serveur (Fernet), jamais renvoyés dans les réponses ni les journaux. Avec `DATABASE_URL`, les connexions UI sont durables (`provider_connections`, migration `013`) et survivent au redémarrage ; legacy `provider_settings` est importé. Le test d’inférence n’est marqué réussi qu’après une réponse modèle réelle. Connexion ≠ modèle : le compositeur envoie `connection_id` + `provider` + `model` + `effort` (`Auto` / `Rapide` / `Approfondi`) ; le tour fige identité/révision/endpoint/modèle et matérialise l’endpoint de **cette** connexion (deux OpenAI-compat A≠B). Capacités effectives = pack ∩ sonde. Anthropic pose un `cache_control` éphémère sur le système quand `cache_prefix` est supporté. La boucle d’outils corrèle les observations par ID d’appel ; `search.cited` et `files.read` exposent des sources consultées distinctes des preuves citées.

Choisir un provider (UI chat ou API) **applique automatiquement** son `CompatibilityPack` sur le harness ReAct unique. Les mocks restent pour le CI.

## UI (auth au démarrage)

Pages servies par le backend (`/` + assets) :

- **Overview** — chat SSE + rail projets (création/sélection, instructions, politique mémoire, fils, sources) + rail canvas
- **Canvas** — espace de code type ChatGPT (Artifact/ArtifactVersion : édition, versions, diff, aperçu HTML)
- **Réglages (⚙)** — connexions, dossier local (racine autorisée, lecture seule), statut Notion/Drive, mémoire, mot de passe, prompts profil
- **Compositeur** — import multi-fichiers + sources projet sélectionnées ; connexion, modèle, effort
- **Bibliothèque** — upload multi + artefacts code versionnés

Le mot de passe est chiffré côté client (RSA) avant l’envoi ; en TLS local le canal est aussi chiffré. Jamais de mot de passe en clair en transit quand l’UI est utilisée.

## API utile

```
GET  /health
GET  /auth/pubkey
POST /auth/register  /auth/login  /auth/logout  /auth/password
GET  /auth/me
GET  /providers
GET|POST /settings/prompts
POST /projects  GET /projects  GET|PATCH /projects/{id}
GET|POST /projects/{id}/sources
POST /conversations  GET /conversations
POST /conversations/{id}/messages
GET  /runs/{id}/events   # SSE (Bearer session OK, cookie optionnel)
POST /attachments   # multi-file
GET  /attachments
GET  /attachments/{id}/download
GET  /attachments/{id}/preview
POST /attachments/{id}/save-to-project
GET  /attachments/{id}/segments
PATCH /attachments/{id}/transcript   # audio transcript éditable
POST /attachments/{id}/revoke
GET|POST /api/tokens                 # jetons applicatifs (secret révélé une fois)
POST /api/tokens/{id}/revoke
POST /v1/turns                       # même ConversationService que la SPA
GET  /v1/turns/{id}                  # état + résultat structuré (?wait=1)
POST /v1/turns/{id}/cancel
GET  /v1/turns/{id}/events           # SSE rejouable (cursor / Last-Event-ID)
POST /v1/audio/speech                # TTS harness (pas de voix temps réel)
GET  /isolation
POST /corpus/ingest  POST /corpus/query  GET /corpus/stats
GET|POST /connectors/local-folder
POST /connectors/local-folder/{id}/sync|revoke
GET  /connectors/remote/status  POST /connectors/remote/fetch
GET  /artifacts
POST /artifacts
GET  /artifacts/{id}
GET  /artifacts/{id}/content
POST /artifacts/{id}/versions
GET  /artifacts/{id}/diff
POST /artifacts/{id}/restore
GET  /artifacts/{id}/preview
```

### API `/v1/turns` (Lot 5)

1. Session UI → `POST /api/tokens` (scopes conversation/projet/sources/plafond/effort/providers) → secret `dm_live_…` + empreinte serveur `fp_…` (secret non rejouable).
2. Client sans cookie : `Authorization: Bearer dm_live_…` sur `/v1/turns` + SSE.
3. Parties typées `text|image|audio` (SPA et `/v1/turns` partagent le même staging) ; vision native si `pack.vision`, sinon OCR/texte ; Anthropic convertit `image_url` → blocs `image`.
4. Audio : Whisper live si `OPENAI_API_KEY` + `DM_ASR_MODE=auto|live` ; sinon statut explicite `preview` / `unavailable` (jamais un stub présenté comme transcription réelle). Transcript éditable = nouvelle version (`manual`).
5. Résultat : `effective_model`, `references`, `files`, `counters`, modalités, usage instrumenté.
6. Exemple : `python scripts/v1_turns_client.py --self-test` ou `DM_API_TOKEN=… python scripts/v1_turns_client.py "…"`.

Voix temps réel et génération d’images = hors scope (lots séparés) — marquées `unavailable` dans `/capabilities`. TTS = `preview`.

## Layout (nouveautés 0.9)

- `scripts/install.sh`, `scripts/init_db.sh`, `docker-compose.yml`
- `db/migrations/008_auth_attachments_embeddings.sql` … `017_lot5_api_tokens_modalities.sql`, `db/seed/`
- `app/auth` — scrypt + envelope RSA + sessions
- `app/api_tokens` — jetons applicatifs révocables (empreinte serveur)
- `app/turns` + `app/modalities` — façade `/v1/turns` + parties typées
- `app/embeddings` — provider field (gemini / openai-compat / ollama / local)
- `app/classifiers` — intent/labels via gateway provider
- `app/attachments` — pipeline déterministe avant LLM + bibliothèque + transcript audio
- `adapters/http/static` — UI embarquée (onglet Capacités = statut réel)
- `scripts/v1_turns_client.py` — client sans cookie
- Mémoire hybride (lexical + embeddings) branchée sur `ContextBuilder` / harness §3.3

## Status (réel vs stub)

| Area | State |
| --- | --- |
| SQL migrations 001–010 from zero | Real (chat text works without pgvector) |
| Install script | Real (Postgres via Docker when available) |
| Auth + RSA password envelope + TLS serve | Real; `seed-admin` and `dm serve` share the same account store when `DATABASE_URL` is set |
| Durable chat path (accounts → messages, runs, journal) | Real under `DATABASE_URL`; in-memory stores remain for tests/demos |
| Run executor vs SSE | Real: POST starts one executor (lease); SSE is journal reader only; `run.completed` / cancel / idempotency keys |
| UI chat reload / new chat / stop | Real (embedded SPA keeps fil + modèle; frames SSE défaut `message`) |
| Unified context → provider messages | Real: budget scaled to pack `context_tokens`; assembly hash + `provider_request_hash` + per-turn manifest; `DM_SIMPLE_CHAT=1` skips aux |
| Generation ceiling | Real: Auto / 32768+ (profile → thread → turn); window/input/output/reserve/effort séparés ; états `COMPLETE` / `OUTPUT_LIMITED` / `REFUSED` / `CANCELLED` |
| Judgment policy | Real once via prompt catalog `system.main` 9.1 (+ fingerprint) ; contract stays thin ; fixtures qualité `tests/fixtures/prompt_quality_cases.json` |
| Prompt catalog 9.1–9.9 | Real: version + empreinte par template (`app/prompt/catalog.py`) branché intake/mémoire/compaction/postprocess |
| CallPort instrumentation | Real: phase/latence/TTFT/tokens/cache/coût près du port provider ; 8 tours contre-audit = 1 main, 0 aux |
| Durable compaction | Real: versioned `conversation_compactions` (+ in-memory store for tests) |
| Tool-call continuation dialects | Real for OpenAI-shaped / Anthropic / Gemini (assistant tool block before results) |
| Embeddings (Gemini/OpenAI-compat) | Real when keys/base URL set; local hash fallback |
| Classifiers via provider | Real via gateway (mocks without keys) |
| Hybrid memory retrieval | Real (SQL/lexical first, vectors if gain; claim types assertion/exemple/hypothèse/correction/négation/rapporté ; scopes profil/projet/fil/temp) |
| Attachment text/json/zip safe | Real |
| Attachment multi-upload + versioned segments (digest/provenance/rights) | Real ; PG store when `DATABASE_URL` |
| Project rail + sources + memory policy + versioned URL | Real |
| Corpus bounded parallel ingest + lexical retrieve + coverage/gaps | Real |
| Local folder connector (authorized root, read-only default) | Real |
| Notion / Drive remote read | Real **if** `NOTION_API_KEY` / `GOOGLE_DRIVE_TOKEN` ; else clear « local alone » status |
| PDF text / image OCR | Real if `pypdf` / tesseract installed; else structural stub with pages/zones |
| `code.exec` in chat registry | Real: workspace R/W, host.command allowlist, receipts, network off by default |
| Durable assets (attachments + artifacts) | Real: PG metadata + local volume (`LocalObjectStore`) for bytes |
| Canvas pins next-turn | Real: persisted (`canvas_pins`) ; version injected after restart |
| Application API tokens | Real: hash + fingerprint server-side ; revoke ; rate limit ; scopes |
| `/v1/turns` over same harness | Real: create / state / cancel / SSE replay ; structured result |
| Typed modalities (vision / OCR / audio) | Real: SPA+API same plan ; native vision (mock-alpha pixels + live keys) ; OCR fallback ; ASR Whisper when keyed else `preview`/`unavailable` ; transcript versionné |
| TTS `/v1/audio/speech` | Preview/stub — not realtime voice |
| Realtime voice / image generation | Out of scope Lot 5 (`unavailable` in capabilities) |
| Object/vector durable PG | Partially: SQL + local volume for objects; vectors optional pgvector |
| Connectors OAuth calendar/mail stubs | Still stubs (prior phases) |
| Local folder connector (bounded sync) | Real: identity/revision/cursor ; revoke → corpus prefix purge ; bindings process-local |
| Project URL capture | Real: versioned captures → corpus (no silent overwrite) |
| Notion remote | Fixtures + pagination/resume ; live when `NOTION_API_KEY` |
| Corpus LLM phases | Real: select/batch/synthesize/verify under budget (`POST /corpus/phases`) |
| `research.deep` in chat allowlist | Real: announced ; simple auto-run stays `search.cited` |
| CI matrix (unit / PG / transport / chromium / effects / cost / live) | Real jobs ; live smokes optional + non-blocking |
