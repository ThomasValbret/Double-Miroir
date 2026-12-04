# Lot 12 — Restricted execution and autonomous repair

The existing run engine is reused: a delegated objective is a real durable
run, not a simulated answer or separate inference implementation.

## Owner-authorized scope

An Objective may declare worker_mode: text or public_research. This field is
not available to the model's plan proposal schema. The owner may also set a
worker_transport {provider, model, connection_id}; its resolved identity is
frozen at mission creation. Non-worker objectives and cognitive reviews retain
the original transport. One mission-wide alternate transport is supported.

The worker only receives the objective, criterion, explicit accepted dependency
excerpts and (if applicable) bounded repair feedback. No ambient conversation,
profile/project instructions, memory, attachments, project corpus, canvas pins,
auto preloads, auxiliary rewrite, postprocessing or implicit artifact promotion.
Platform/provider/contract layers remain in force. No separately persisted worker
conversation: run and result remain visible in the owner's conversation.

Text workers have zero tool authority. Public research workers may invoke
search.cited (forced web_public), research.evidence (same-run public search span)
and evidence.cite (same-run reread span), within six native calls maximum. Actual
invocation checks enforce the host scope, run/profile/project identity, effect
class and public evidence lineage even if an allowlist is forged. Public search
requires explicit permission to send a targeted query to the public backend;
do not include confidential data in an objective or selected dependency.

## Bounded repair

Set max_repairs (1–8) and repair_budget_usd (positive). The latter is subtracted
from normal execution and cognitive allocations, and divided across the global
repair slots. Only a successfully completed, pure text worker objective with
text_only explicitly set may be retried after exact mismatch or a validated
negative semantic review. No retry of uncertain, failed, out-of-budget or
effectful runs. Exact output cannot be overridden by semantic judgment.
A new run gets a new idempotency key and budget. The rejected run, message
hash, reason and plan revision are persisted before dispatch. The candidate
hash is rechecked before reuse. Repeated identical candidates stop in review;
failure to meet the criterion never advances the cursor. A new review is bound
to the new attempt, not inherited from the rejected candidate.

The existing advance/drive endpoints execute these features. drive(max_runs)
includes repair runs in its bound; no detached worker scheduler is introduced.
Costs are estimates, not an external billing guarantee; provider timeouts and
interrupted requests remain subject to the existing conservative run recovery.

## Limits

Sequential execution, one alternate worker transport, no arbitrary code/shell/
file/connector authority for delegates, no nested workers or automatic retry of
effects. Public research requires human acceptance; a search receipt is not a
proof of truth. No durable scheduling or parallel DAG execution yet. No live
paid tests; CI uses deterministic provider and tool fixtures.
