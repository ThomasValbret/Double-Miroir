# Architecture notes — Python foundations

Vision document: Project store `docs/architecture-tome-1.md`.

## Adaptation from Tome 1

Tome 1 sketched a Nim modular monolith. Phase 1 implements the same shape in **Python**:

| Tome path | Python layout |
| --- | --- |
| `contracts/` | `contracts/` (JSON Schema) |
| `src/domain/` | `src/double_miroir/domain/` |
| `src/app/run/` | `src/double_miroir/app/run/` |
| `src/app/tools/` | `src/double_miroir/app/tools/` |
| `src/adapters/persistence/` | `src/double_miroir/adapters/persistence/` |
| `src/app/prompt/` | `src/double_miroir/app/prompt/` |
| `src/app/context/` | `src/double_miroir/app/context/` |
| `src/app/memory/` | `src/double_miroir/app/memory/` |
| `src/workers/` (connectors) | `src/double_miroir/app/connectors/` |
| `src/workers/` (research/multimodal) | `src/double_miroir/workers/` |
| `src/app/` (research) | `src/double_miroir/app/research/` |
| `src/app/` (multimodal) | `src/double_miroir/app/multimodal/` |
| `src/adapters/providers/` | `src/double_miroir/adapters/providers/` + `src/double_miroir/app/providers/` |
| `src/adapters/http/` | `src/double_miroir/adapters/http/` |
| `src/sandboxd/` | `src/double_miroir/sandboxd/` |
| collaboration / exploitation | `src/double_miroir/app/collaboration/`, `src/double_miroir/app/ops/` |
| `sandbox/images/` | `sandbox/images/` |
| `db/migrations/` | `db/migrations/` |
| `evals/` | `evals/` (+ parity / canaries) |

## Invariants enforced in code

- Domain package has no provider/network imports.
- ReAct transitions validated before persistence.
- Tool content checked against privilege escalation keys.
- Side effects go through an idempotent receipt ledger.
- Orchestrator owns cancel, budget, checkpoint, resume.
- Provider is locked for the lifetime of a run (gateway refuses switch).
- Prompt layers are versioned; history/tool content is tagged untrusted.
- Workspace reads require an acting profile (isolation errors on cross-access).
- SSE `id` equals `RunEvent.seq` for resume after disconnect.
- Tool observations and evidence sources stay `untrusted=True`; citations require a retrieved `SourceSpan`.
- Context builder applies ACL, per-bucket token budgets, provenance, and an assembly hash.
- Artifacts are versioned outside the message thread (object-store content refs).
- Sandbox network is off by default; execution tools declare `EffectClass` and go through policy + receipts.
- Git: dedicated `cursor/` task branch, hooks never auto-executed, secret scan + tests before commit, Approval required before push toward protected branches.
- Repo instruction files are untrusted guidance and cannot elevate permissions.
- Memory writes are controlled: contradictions version / pending-resolve (never silent overwrite); explicit vs inferred preferences stay distinct.
- Explicit preference corrections activate the new value and supersede the prior (trace kept); subject keys stay value-independent when a `:`/`=` separator is present.
- Memory vectors are indexed on write; hybrid search never re-encodes the corpus; forget/purge drop derived embeddings.
- Attachments keep head+tail under budget, expose path/page segments, link message→pièce, and share the same pipeline as `files.read`.
- Canvas edits pin the chosen version (+diff) for the next turn’s context assembly (run/message/artefact linked).
- Thread search is lexical over titles/messages (ACL-scoped); Markdown citation footnotes render from retrieved spans only.
- Memory search always requires actor==profile ACL filters; project-scoped rows stay isolated.
- Deep research uses a **public-web** backend by default (DuckDuckGo HTML + Wikipedia + page fetch) — no Tavily/Brave/Serper/Bing key required. Synthetic corpora remain for offline demos (`DM_RESEARCH_STUB_FALLBACK=1`). Capability status: `harness` (not qualified until broader live bake).
- Étape 5 UI: Markdown/code fences, citations navigables, édition/régénération avec filiation (`parent_message_id` / `supersedes` / `hidden`), panneau `/capabilities` (qualified|harness|experimental|unavailable).
- Stubs (OAuth, multimodal, deep research web) are demo-only — surfaced as experimental/unavailable, never as qualified.
- Connectors use minimal OAuth scope stubs (opaque handles), incremental sync cursors, revoke, source ACL propagation, and resync.
- Deep research diversifies source families, fills a coverage matrix, records contradictions, and stops on coverage / cost / no-progress — policy budgets cannot be raised by the model.
- Research and multimodal workers persist checkpoints before continuing; resume restores working memory without hidden model state.
- Multimodal: vision path is real (SPA+/v1/turns typed parts; Anthropic image conversion). ASR is Whisper when keyed, else explicit `preview`/`unavailable` (never a stub sold as live). TTS remains preview/stub; realtime voice out of scope. All retrieved / generated media stays untrusted.
- Provider routing uses compatibility packs (quality / cost / risk / residency / tools); the model cannot override policy preferences.
- Provider failover creates a new run from a portable checkpoint; missing tools/capabilities require explicit degradation acceptance (never silent).
- Collaboration roles (owner→viewer) gate share / comment / review / approval; self-approval is denied; audit events are recorded.
- Quotas, rate limits, step/provider cost ledger, and basic retention/export harden exploitation without raising model privileges.
