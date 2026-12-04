# Lot 13 — Durable DAG scheduler

The existing serial mission remains the default. DAG is opt-in via
dag_parallelism (1–4), with a complete explicitly approved objective list.
All DAG objectives must declare a restricted worker_mode from lot 12.
The DAG plan is immutable: no model-created execution authority or revision
of in-flight branches. The prior sequential planning/revision path is unchanged.

## State and budget

One mission snapshot remains the only ledger. Each node has a persisted slot
(index, status, dispatch key, active run, detail). The root cursor is a count of
accepted objectives, not an index into a sequential queue. A node is runnable
only when every declared predecessor has an accepted witness. Ready but
dependent nodes are not eligible. The global mission may be in review while
independent nodes remain eligible; slot states are authoritative.

The coordinator acquires a PostgreSQL session advisory lock to serialize state
transitions across processes, then uses the existing revision CAS. It releases
the lock before running provider streams. Branch projections reuse the serial
mission dispatch, acceptance, repair and auxiliary-call implementations without
creating child mission rows. Concurrent streams each use their own run lease.
A reservation with no durable command is held indefinitely; it is not replayed.
Other independent branches can progress if there is capacity. Uncertain aux
calls pause admission. No automatic replay of interrupted or effectful runs.

The existing budget envelopes are shared across branches: each initial node
gets its fixed share (equal by default, or proportional to owner-supplied
positive dag_cost_weights); each repair and auxiliary call consumes a separate
reserved share. No dynamic transfer of unused balances. Up to three owner-approved dag_fallback_transports are bound at creation.
Before reserving a new run, an unavailable or identity-changed transport may
be replaced by the next eligible frozen fallback. Each slot persists its
selected transport and switching receipts. Never switch a reserved or running
command; never silently upgrade credentials. If no approved transport is
available, block the node. A rejected candidate does not satisfy an edge. Repairs and reviews are scoped by node and attempt.
Negative semantic reviews may detect the same underlying defect despite changed
wording: require exact quotations from both candidates, then stop in review.
This is advisory model judgment, not a proof of semantic equivalence.

## API

POST /missions with dag_parallelism, explicit restricted objectives and optional
auto_schedule (default false). Existing advance starts eligible runs concurrently;
drive with max_runs executes bounded synchronous waves. The max_runs bound counts
streams attempted by that drive, including repairs. GET /missions/{id} returns
dag_slots, global acquired witnesses, budget ledger and scheduling state.

POST /missions/{id}/accept and /review take objective_index plus the current
global revision (accept also requires note). Existing serial APIs are unchanged.
POST /missions/{id}/schedule takes revision and enabled boolean, explicit opt-in.
Pause prevents new scheduled advancement; it does not cancel already admitted
runs. POST cancel stops new admissions, requests cancellation of linked runs
and marks pending nodes cancelled. A missing command must be reconciled, even
during cancellation.

GET /missions/{id}/results returns the deterministic accepted-witness manifest,
in topological index order, exact hashes, bounded excerpts and citation refs,
plus missing indices. A join objective may explicitly depend on several
branches; only their accepted excerpts are passed to it. Its own acceptance is
subject to the same gates. No implicit LLM synthesis invents an accepted result.

## Scheduler process

Run migrations then start explicitly:
    dm mission-worker --once
    dm mission-worker --poll-seconds 2 --max-runs 4

Requires DATABASE_URL (or --database-url). Only missions opted in by their
owner, plus requested cancellations, are scanned. The indexed persistent queue
uses keyset paging. The process rechecks opt-in and ACL under the mission lock.
Restart rescans persistent slots. No automatic worker start in the HTTP server;
a service supervisor may keep the CLI process alive. Each process drives missions
sequentially, with concurrent independent branches inside each mission. The cap
is per mission, not a distributed provider-wide quota. Scheduler logs identifiers,
states, and error types, not prompts or user text.

## Deliberate limits

No unrestricted worker execution, automatic new plan after a failure, arbitrary
DAG editing, dynamic budget redistribution, cross-run effect reconciliation,
or native multi-mission parallelism in one scheduler process. A blocked node
does not magically migrate to a different model. Unknown calls require operator
reconciliation. No real paid provider tests; fixtures prove runtime paths,
concurrent streaming, durable gating, recovery and budget reservations.
