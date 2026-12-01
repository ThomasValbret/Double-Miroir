# Double-Miroir

Durable **agentic execution** platform (Python modular monolith).

After Tome 1: **unified chat harness** — HTTP provider adapters (OpenAI, Anthropic, Gemini, Azure, Mistral, Groq, DeepSeek, Cohere, Ollama, OpenAI-compatible) plus intake/rewrite/compaction/§3.3 context/tool loop/postprocess wired into the existing ReAct `ConversationService` (no second agent loop; no moderation).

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
dm demo-research
dm demo-ops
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

- `contracts/` — JSON Schema (events, tools, API, providers, sources, artefacts, context, sandbox, memory, connectors, research, workers, multimodal, collaboration, ops)
- `src/double_miroir/domain/` — entities + ReAct FSM (no provider imports)
- `src/double_miroir/app/run/` — orchestrator, journal, checkpoints
- `src/double_miroir/app/prompt/` — versioned instruction compiler
- `src/double_miroir/app/context/` — ACL + token budgets + assembly hash (+ memory bucket)
- `src/double_miroir/app/memory/` — controlled write, contradiction, search, expiration, isolation
- `src/double_miroir/app/connectors/` — OAuth stubs, sync, revoke, ACL propagation
- `src/double_miroir/app/research/` — deep research coverage / contradictions / stop / cost
- `src/double_miroir/app/multimodal/` — image, ASR, TTS, interruptible voice (stubs)
- `src/double_miroir/app/providers/` — routing + portable-checkpoint failover
- `src/double_miroir/app/collaboration/` — roles, share, comments, reviews, approvals, audit, spaces
- `src/double_miroir/app/ops/` — quotas, rate limits, retention/export
- `src/double_miroir/app/artifacts/` — versioned canvas / documents
- `src/double_miroir/app/conversation/` — single chat harness (intake, compaction, tools, postprocess) on ReAct
- `src/double_miroir/app/tools/` — registry, policy, receipts, read + execution + phase-6 tools
- `src/double_miroir/app/git/` — task branches, diff review, secrets, push approvals
- `src/double_miroir/workers/` — durable research / multimodal workers with checkpoint resume
- `src/double_miroir/sandboxd/` — environment supervision + sandboxed execution
- `src/double_miroir/adapters/providers/` — gateway + mocks + HTTP adapters (env-gated)
- `src/double_miroir/adapters/http/` — Starlette API + SSE
- `src/double_miroir/adapters/persistence/` — workspace isolation + PG + stubs
- `sandbox/images/` — reproducible environment recipes
- `db/migrations/` — schema through phase 7 (rotation, collaboration, quotas)
- `evals/` — reference + adversarial + parity/canary cases

## Status

| Area | State |
| --- | --- |
| Domain + ReAct + orchestrator | Real (phase 1) |
| Event journal + checkpoints | Real (in-memory; PG writer) |
| Prompt compiler (platform/project/profile) | Real |
| Profile / project isolation in storage | Real (in-memory workspace) |
| Providers + compatibility packs | Mocks always; HTTP adapters when env keys/base_url set |
| Chat harness (intake→post) on ReAct | Real (aux + frontier via same gateway; no censorship) |
| Quality / cost / risk routing | Real (policy-owned) |
| Failover via portable checkpoint | Real (explicit degradation; no silent tool reuse) |
| Parity / canary evals | Real (light harness) |
| Collaboration roles / share / comments / reviews / approvals / audit | Real (in-memory; PG migration anchors) |
| Personal / team spaces | Real |
| Quotas + rate limits | Real |
| Cost telemetry (step/provider) | Real (in-memory ledger; was stub) |
| Retention / export | Real (basic) |
| HTTP API + SSE resume cursor | Real (Starlette) |
| Messages ↔ runs / RunEvents | Real |
| Cited search + evidence register | Real (local corpus) |
| Deep research (coverage / contradictions / stop / cost) | Real over diversified stub corpora (no live web) |
| Durable workers + checkpoint resume | Real (in-memory; PG migration anchors) |
| File detect / parse | Real for text/md/json/html; PDF/image OCR **stub** |
| Versioned artefacts / canvas | Real (in-memory + object-store stub refs) |
| Context builder (ACL, budgets, hash) | Real (+ memory + research evidence) |
| Sandbox supervisor + code.exec | Real (reinforced subprocess; microVM driver **stub**/unavailable in CI) |
| Environment recipes | Real (`sandbox/images` + builtin catalog) |
| Git task branch / diff / secrets / tests / commit | Real (ephemeral worktree; remote push **simulated**) |
| Approval before protected push | Real |
| Repo hooks auto-run | Never (explicitly skipped) |
| Memory taxonomy / contradiction / expire / forget / export | Real (in-memory service; PG migration anchors) |
| Memory ACL anti-leak filters | Real |
| Connectors OAuth | **Stub** handles + minimal scopes (no live IdP) |
| Connector incremental sync / revoke / ACL / resync | Real against stub remote queue |
| Image generate / edit | **Stub** provider (object-store refs) |
| Transcription / TTS | **Stub** providers |
| Interruptible voice conversation | Real session/barge-in architecture + stub ASR/TTS |
| Object / vector stores | Still stubs |
| UI | Not started |
