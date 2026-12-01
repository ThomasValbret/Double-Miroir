# Double-Miroir

Durable **agentic execution** platform (Python modular monolith).

Phase 5: advanced memory taxonomy (write / contradiction / expire / forget / export) with real profile/project ACL isolation, plus connector OAuth stubs (incremental sync, revoke, ACL propagation, resync) wired into the context builder.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

dm demo-run
dm demo-chat
dm demo-read
dm demo-exec
dm demo-memory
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

- `contracts/` — JSON Schema (events, tools, API, providers, sources, artefacts, context, sandbox, memory, connectors)
- `src/double_miroir/domain/` — entities + ReAct FSM (no provider imports)
- `src/double_miroir/app/run/` — orchestrator, journal, checkpoints
- `src/double_miroir/app/prompt/` — versioned instruction compiler
- `src/double_miroir/app/context/` — ACL + token budgets + assembly hash (+ memory bucket)
- `src/double_miroir/app/memory/` — controlled write, contradiction, search, expiration, isolation
- `src/double_miroir/app/connectors/` — OAuth stubs, sync, revoke, ACL propagation
- `src/double_miroir/app/artifacts/` — versioned canvas / documents
- `src/double_miroir/app/conversation/` — vertical slice service
- `src/double_miroir/app/tools/` — registry, policy, receipts, read + execution tools
- `src/double_miroir/app/git/` — task branches, diff review, secrets, push approvals
- `src/double_miroir/sandboxd/` — environment supervision + sandboxed execution
- `src/double_miroir/adapters/providers/` — gateway + mock-alpha / mock-beta
- `src/double_miroir/adapters/http/` — Starlette API + SSE
- `src/double_miroir/adapters/persistence/` — workspace isolation + PG + stubs
- `sandbox/images/` — reproducible environment recipes
- `db/migrations/` — schema for runs, messages, sources, artefacts, environments, memory, connectors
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
| Context builder (ACL, budgets, hash) | Real (+ memory bucket) |
| Sandbox supervisor + code.exec | Real (reinforced subprocess; microVM driver **stub**/unavailable in CI) |
| Environment recipes | Real (`sandbox/images` + builtin catalog) |
| Git task branch / diff / secrets / tests / commit | Real (ephemeral worktree; remote push **simulated**) |
| Approval before protected push | Real |
| Repo hooks auto-run | Never (explicitly skipped) |
| Memory taxonomy / contradiction / expire / forget / export | Real (in-memory service; PG migration anchors) |
| Memory ACL anti-leak filters | Real |
| Connectors OAuth | **Stub** handles + minimal scopes (no live IdP) |
| Connector incremental sync / revoke / ACL / resync | Real against stub remote queue |
| Object / vector stores / costs | Stubs |
| UI | Not started |
