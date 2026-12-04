# Lot 11 — cognitive mission supervision

Backward-compatible extension of lot 10, using the same mission CAS and run engine.
Set cognition_budget_usd (>0, smaller than max_cost_usd) and max_aux_calls explicitly.
The cognitive portion is separated from execution slots. Each auxiliary attempt
reserves a fixed share before calling the existing measured CallPort. An uncertain
or lost attempt is not replayed; it blocks further progression. A provider bill
is not a hard local spending cap.

- Create with planning_slots (1–16), no objectives, and an explicit cognition budget.
  Advance or propose with revision triggers a tool-free planner. It returns a
  structured ordered DAG; backward dependencies only, no permission/budget fields.
  The plan remains a proposal until approve-plan with the current revision.
- Existing ready missions may propose a replacement of the pending suffix and
  approve it without changing the number of execution slots or completed objectives.
- An objective may specify specialty (analysis, research_synthesis, code_review,
  writing). A tool-free specialist sees only its task, criterion and bounded excerpts
  of accepted dependencies. Its advisory output is a separate untrusted context
  layer in the ordinary run, never an instruction or citation.
- Review a completed candidate through review with revision, using a distinct
  tool-free call on the same locked provider/model. Require a verbatim quote for
  pass. Non-read receipts prevent linguistic acceptance. Default: advisory only.
  Explicit auto_review_text plus text_only on the objective opts into model
  judgment of text-only criteria; accepted_by=model_review distinguishes this
  from an exact oracle or human review. The planner cannot set text_only.
  It is not independent factual verification. Uncertain/failing review pauses.
- All actions are authenticated session endpoints. Cognitive results and attempts
  are stored in the mission snapshot. No new scheduler or unbounded retry loop.

Limitations: topological sequential execution, not parallel workers. Specialist
roles are narrow inference delegates, not separately tooled agents; no separate
provider selection yet. Planner proposals require explicit approval; negative
review pauses for human resolution, not automatic retry of possibly effectful
work. No cross-run effect reconciliation. Context is bounded and costs estimated.
No live paid tests in this delivery.

Manual revise also permits replacing an invalid initial plan while preserving
authorized slots and consumed reservations. Replanning uses bounded accepted
witness excerpts. Automatic text acceptance additionally rejects any recorded
tool invocation, receipt, artifact or citation; advisory review remains available
for read-only results. A specialist layer that causes context overflow is removed
before refusing a turn. Per-attempt provider/model, usage quality and token counts
are persisted when available.
