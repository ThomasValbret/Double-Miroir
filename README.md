# Double-Miroir

Durable **agentic execution** platform (Python modular monolith).

Phase 3: read tools + artefacts — cited search, file detect/parse, versioned canvas, first context builder.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

dm demo-run
dm demo-chat
dm demo-read
pytest
```

### HTTP + SSE

```bash
dm serve --port 8080
# GET  /health
# GET  /providers
# POST /profiles  /projects  /conversations
# POST /conversations/{id}/messages
# GET  /runs/{id}/events?cursor=0   # SSE, id = resume cursor
# POST /runs/{id}/cancel
# POST /runs/{id}/resume
```

### Optional PostgreSQL

```bash
cp .env.example .env
export DATABASE_URL=postgresql://double_miroir:double_miroir@localhost:5432/double_miroir
dm migrate
```

## Layout

- `contracts/` — JSON Schema (events, tools, API, providers, sources, artefacts, context)
- `src/double_miroir/domain/` — entities + ReAct FSM (no provider imports)
- `src/double_miroir/app/run/` — orchestrator, journal, checkpoints
- `src/double_miroir/app/prompt/` — versioned instruction compiler
- `src/double_miroir/app/context/` — ACL + token budgets + assembly hash
- `src/double_miroir/app/artifacts/` — versioned canvas / documents
- `src/double_miroir/app/conversation/` — vertical slice service
- `src/double_miroir/app/tools/` — registry, policy, receipts, cited search, files
- `src/double_miroir/adapters/providers/` — gateway + mock-alpha / mock-beta
- `src/double_miroir/adapters/http/` — Starlette API + SSE
- `src/double_miroir/adapters/persistence/` — workspace isolation + PG + stubs
- `db/migrations/` — schema for runs, messages, sources, artefacts
- `evals/` — reference + adversarial cases

## Status

| Area | State |
| --- | --- |
| Domain + ReAct + orchestrator | Real (phase 1) |
| Event journal + checkpoints | Real (in-memory; PG writer) |
| Prompt compiler (platform/project/profile) | Real |
| Profile / project isolation in storage | Real (in-memory workspace) |
| Two providers + compatibility packs | Mock adapters (`mock-alpha`, `mock-beta`) |
| HTTP API + SSE resume cursor | Real (Starlette) |
| Messages ↔ runs / RunEvents | Real |
| Cited search + evidence register | Real (local corpus; deep research later) |
| File detect / parse | Real for text/md/json/html; PDF/image OCR **stub** |
| Versioned artefacts / canvas | Real (in-memory + object-store stub refs) |
| Context builder (ACL, budgets, hash) | Real |
| Object / vector stores / costs | Stubs |
| Sandbox / Git / execution | Not started (phase 4) |
| UI | Not started |
