# Lot 17 — Product counter-audit and graphical pass

Baseline: fa1f02e79ddb257d21815166588cc8ade9915c80 (merged PR 48).
The exact preceding PR head has 8 successful CI jobs:
https://github.com/ThomasValbret/Double-Miroir/actions/runs/47379364612.
The original Notion audit (42a70f92670b8153a166eba3e1716afd), its 14-point
Cursor mandate, counter-audit 436d523, and lot 01–16 receipts were reviewed.
This is source/receipt review, not a fresh live-provider benchmark.

## Reconciliation of original mandate

| Original area | Implemented evidence | Residual work |
|---|---|---|
| Baseline and acceptance | CI jobs, tests/test_post_129fac8_sentinels.py, browser mission witness | Unified end-to-end benchmark and live opt-in results |
| Tool dialects and authority | wire.py, worker_scope.py, strict transport tests, native ReAct | Real provider compatibility, independent native reads still mostly sequential |
| Memory | docs/intelligent_memory.md, test_intelligent_memory.py | Distributed write fencing; local neural calibration; bounded archives and coarse exclusion; source-derived knowledge is not automatically durable memory |
| Context | test_adaptive_context.py, test_context_continuations.py | Initial context stays frozen, selection quality/ablation; estimate accuracy and private-context re-admission |
| Search | docs/adaptive_deep_research.md, test_adaptive_deep_research.py | Live public backend, semantic replanning and claim entailment; no mid-request interruption guarantee |
| Many documents | docs/documentary_agent.md, test_documentary_runner.py | 24 batches x 3 segments, honest incomplete coverage; extraction/OCR/tables; cross-run resume UI; semantic accuracy |
| Chat/API | tests/test_post_129fac8_chat_api.py, test_chat_reliability.py | Browser suite broader than old DOM marker check but not all provider/multi-tab/error routes; dedicated API scopes live use |
| Canvas and code | docs/isolated_execution.md, test_linux_isolation.py, test_mission_production.py | Linux host readiness, package management, cgroups/disk quotas, repository worktrees, rich documents |
| Cost/compaction/cache | CallPort and usage ledger, test_post_129fac8_cout.py | Provider billing/cache live, latency and answer quality matched against raw model |
| Prompts | catalog, cognitive recipes, native agentic chat, structured output tests | FR/EN adversarial benchmark, independent quality judgments, no private chain-of-thought claims |
| Sources/modalities | connectors/remote.py, modalities/stage.py, test_realign_lot_connecteurs.py, test_realign_lot_medias.py | Notion/Drive actual account qualification, durable sync/session/revocation, OCR/ASR/TTS live, realtime voice and image generation |
| Qualification | 8/8 prior CI including real Linux, PG, Chromium | Optional live smoke job success does not establish a paid or public network call |
| Failure policy | docs/durable_missions.md, durable receipts | Unknown external effects require reconciliation, no exactly-once claim |
| Lot integration | docs/mission_dag.md, docs/mission_supervisor.md, docs/native_agentic_chat.md | Operational native child runs, graph replan, scheduler service, budget global, fallback UI, live parallel stream |

## Product defects directly found and corrected

* Login depended on a remote executable CDN script and remote web fonts.
  Use browser Web Crypto RSA-OAEP/SHA-256 (server already supports it);
  HTTPS or localhost required, no fallback to plaintext. Native TLS is still
  necessary for transport authentication and session/API protection.
* Invalid custom ceiling was checked after clearing the composer and adding
  optimistic bubbles. Validate first; guard duplicate submissions and
  navigation while an ordinary chat run is active. No new backend authority.
* Thread switch only assigned project_id when truthy; an unscoped thread
  could display previous project's sources. Resolve actual project on
  restoration; allow deliberate unscoped chat; clear stale source panels,
  ignore late source/search results and restore checkbox on PATCH failure.
* Opening a pinned chat artifact via its rail silently loaded latest.
  Pass the selected version to Canvas. Read the actual stored version.
* Minimal markdown rendered headings inside paragraphs, no tables or ordered
  lists, and interpreted citation-like tokens inside inline code. Replace
  with local escaped subset, proper tables/lists/quotes/code, HTTP(S) links;
  no raw HTML, no arbitrary URL schemes. Not a complete CommonMark renderer.
* Chat was visually dense, rail controls unclear and mobile cramped.
  Retain green/beige system, chat-first spacing, collapsible rail/project
  details, keyboard focus, responsive navigation and readable message width.
* Explicit search buttons insert a natural-language draft prefix only,
  never submit or grant new authority; existing intake still decides.
* Read-only owner-scoped run inspection via journal metadata, costs, initial
  context counts/effective ceiling and decision/tool status, never raw prompt
  or tool payload, never starts executor. UI exposes recorded metrics only.

## Next priority

P0 finish real product qualification: single-provider configured UI + actual
API dialect, live search, memory/corpus scenarios and baseline vs harness
evaluation. No paid calls from this lot. P1 durable remote sync and real
modalities; private-context safe re-admission; code repository workflow and
rich documents. P2 mission UX: live branch streams, fallback model choice,
scheduler deployment and graph editing under explicit authority. Scope and
security boundaries must not be weakened to make a demonstration pass.

The browser test added here logs in with real encrypted credentials with
external requests blocked, switches to an unscoped conversation, validates
draft preservation, renders a real streamed table/list/code response, checks
HTML escaping, inspects metrics, and reloads without a second inference.
These are tests to run in CI, not a claim of manual visual inspection.
