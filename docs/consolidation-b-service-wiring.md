# Lot B — Raccordement des services

Base: main 42ee0d3bee7968f4fa83ea77b1d014c2beeec76c (PR #62). Apply `dm migrate` before using the updated server. Migration 025 adds connector_runtime_state only; it does not change existing connection secrets or documents.

## Provider authority

The connection store is authoritative; list() refreshes durable rows. Global aliases exist only for a sole shared enabled connection. Owner-specific transports are addressed by their UUID, and all application mutations reconcile the full provider kind. Invalid materialization invalidates the alias and produces an explicit error (configuration row remains saved, allowing repair). Explicit auxiliary and legacy debate provider selection use the run profile's connection authority, never another profile's private alias. Without an explicit auxiliary, the admitted live model is reused; fixtures can use mock-gamma but do not switch to a live provider. Existing revision checks also cover cached run transports. PostgreSQL configuration writes are revision-conditional.

## Embeddings

Local memory still uses the local embedding policy. Explicit external embedding calls in a composed service require an authorized profile and connection ID or unambiguous kind. Model, endpoint and key are resolved for that connection; cache/vector-space identity includes connection ID + revision. Mistral uses its own endpoint. OpenAI-compatible requires an explicit embedding model (or OPENAI_COMPAT_EMBEDDING_MODEL); other supported defaults are OpenAI, Mistral, Ollama and Gemini. Unsupported composed kinds fail, external errors are not cached as local successes. Standalone legacy CLI adapters still support environment credentials; do not treat them as profile-scoped production paths. Install semantic-memory extra to enable local semantic embeddings with an already downloaded local model (DM_MEMORY_MODEL_PATH). No model download or paid call made by this lot.

## Connector runtime

Local bindings, remote read sessions, cursors and revisions persist in PG. The server uses DM_DATA_ROOT/local-folders unless an explicit root is authorized. The current allowlist is checked again on each scan; reads are byte bounded. Connector mutations take a dedicated advisory session lease; only corpus ingestion/revocation + state commit uses the shared DB transaction. A failed ingestion leaves the cursor unchanged; volatile demos do not promise atomic corpus rollback. Remote session mode is frozen; list sessions with GET /connectors/remote/sessions. Local folder rescan starts explicitly with cursor=0; the cursor is an offset in a sorted bounded scan, not a frozen filesystem snapshot. Direct remote fetch is separate from durable sessions. Revocation invalidates corpus sources by precise prefix, and local project links are revoked. Copies explicitly uploaded with also_upload are independent attachments, not silently deleted. A lost database connection/lease or a filesystem race needs further stress qualification. Remote credentials are still server environment credentials, not per-profile OAuth tokens.

## Composition

The PG composer injects connector runtime stores, durable media metadata (existing media_artifacts table) and the shared local object store. ConnectorService receives the same evidence register, but its OAuth fixtures remain demo only. Image generation/edit and generic ASR are still stubs; voice sessions are transient. Memory's durable vector authority remains PostgresMemoryStore, not the auxiliary standalone VectorStoreStub. The lot does not invent a real image/voice backend or claim semantic quality.

## Verification

Run the new 13 tests:
```bash
dm migrate
pytest -q tests/test_connector_runtime_boundary.py tests/test_consolidation_b.py
```
For the three PG tests, set a disposable migrated DATABASE_URL and DM_REQUIRE_DATABASE=1. The tests use fixture secrets and HTTPX MockTransport; no paid API. The isolated connector boundary tests ran locally on verified exact Git blobs (3/3 pass); full repository and PG qualification pending. DNS to GitHub unavailable in the local container, psycopg/initdb absent. 
