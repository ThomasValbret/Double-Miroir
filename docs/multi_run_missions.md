# Lot 10 — multi-run missions (first operational slice)

A mission is an explicit, operator-approved ordered plan in one owned, non-temporary
conversation. PostgreSQL stores its immutable identity, revisioned plan, cursor,
dispatch reservation, linked runs and acquired message references. The existing
run engine remains responsible for model calls, tools, checkpoints and receipts.
No mission is advertised as durable without PostgreSQL.

Session API (not application tokens):
- POST /missions: conversation_id, goal, objectives (task, criterion, optional exact_output),
  provider/model/connection_id, effort, max_cost_usd, optional steps_per_run,
  seconds_per_run and explicit source_ids.
- GET /missions and GET /missions/{id}: persisted state.
- POST /missions/{id}/advance: dispatch/reconcile one objective or observe its run.
- POST /missions/{id}/drive with {"max_runs":2}: bounded synchronous driver; stops
  on review, failure, uncertainty or a waiting run.
- POST /missions/{id}/accept with revision and note: operator acceptance of the
  actual final message, not model self-certification.
- POST /missions/{id}/revise with revision and objectives: replaces only the
  pending suffix, preserving completed objectives and the fixed number of slots.
- POST /missions/{id}/cancel: request cancellation and observe terminal run.

An exact_output contract permits mechanical acceptance of an exact final string;
it is not semantic verification. Otherwise an operator must accept. Every new
run passes ordinary admission; prior model output is not injected as an instruction.
Each slot has a fixed share of the mission cost limit, reserved before dispatch.
Actual billed usage of interrupted calls can remain unknown; this is not a
provider-side spending cap. No budget is recovered by revising a plan.

A crash before command linkage is recovered only if the existing command registry
provides a matching run; no new run is admitted for an uncertain reservation.
A failed run blocks the mission. No automatic retry of external effects across
runs. Existing per-run receipt rules apply; cross-run semantic effect reconciliation
is still needed. The synchronous driver is not an always-on worker. Automated
semantic acceptance, model-authored plan proposals, delegation, UI, and recovery
of orphan admission without a committed command remain future work.

Tests use mock-alpha and PostgreSQL; no paid calls.

Additional guards: accepted witnesses retain a content hash; an unfinished terminal
message is finalized by the run engine before acceptance. The connection identity
and revision plus the admitted provider/model are checked at dispatch and linkage.
Pending non-read receipts block progression; any observed non-read receipt requires
operator review instead of exact-output auto-acceptance. This covers receipts linked
to a run, not arbitrary external effects or a provider-side reconciliation oracle.
