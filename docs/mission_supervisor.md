# Lot 15 — Mission supervisor

The embedded SPA now has a Missions tab and a Create mission button beside
the chat. The latter copies the draft into a mandate without sending it or
clearing the composer. Returning to the chat reloads committed messages when
no ordinary chat run is active, preserving the draft. The active conversation is the creation scope; the list
defaults to that conversation, with an explicit all-my-threads filter.

Create a mission with an explicit budget, principal and optional worker model,
manual objectives or a sequential model proposal, dependencies, parallelism,
cognitive and repair allocations, and step/time caps. Production objectives
have structured output-file and CLI-case editors. The JSON array field for
CLI arguments preserves argv boundaries; expected stdout includes newlines.
Creation does not start inference. Explicit buttons propose/approve, advance,
drive bounded waves, request reviews, accept or explicitly reject with an operator note, opt in/out
of the scheduler, and cancel. Sequential uncommitted suffixes can be edited in
the advanced JSON editor; the server enforces plan invariants. DAGs are immutable.

The graph groups nodes by dependency depth (or sequential position); dependency
buttons locate predecessor nodes. States and receipts are server-owned. A node
is accepted only when present in the accepted witnesses. Per-node allocation
and mission reserved/settled costs are estimates, not live billing. Run
inspection shows actual persisted steps/cost, sanitized journal events and
the bounded complete candidate. A summary-only query refreshes the actual run
state and cost without the journal. Explicit operator rejection blocks the
selected objective, preserves its candidate, and cannot implicitly retry or
satisfy its dependents. Independent branches remain eligible. The new GET /missions/{id}/runs/{run_id}
requires a session, mission ownership, and linked run identity; it never
starts a run or streams SSE. It does not expose raw prompts or tool inputs.

The production inspector displays host case results and pinned artifact
versions. Opening a file rechecks the accepted manifest and compares the
returned version, digest and actual UTF-8 bytes using Web Crypto. It refuses
an unverifiable file (HTTPS/localhost needed), and downloads only the exact
verified bytes. Passing but not yet received files are labeled candidates.

Polling every 2.5 seconds while the tab is open is read-only, never an
automatic advance. Closing the tab stops polling; an explicitly submitted
command is not cancelled by navigation. The revision is included in operator
actions. Conflicts are shown, never automatically retried. Logging out clears
the supervisor view. No new dependency is required at runtime.

Limits: the scheduler is a separate operator process; enabling a mission
does not start that process. No live token feed from parallel workers;
inspect the persisted journal instead. No graphical editing of approved DAGs,
unrestricted workspace browser, dynamic fallback configuration UI, or per-run
cancellation/resume beyond existing mission commands. Review is an operator
decision, not a model chain-of-thought display.
