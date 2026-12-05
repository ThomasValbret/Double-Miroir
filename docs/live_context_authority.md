# Lot 24 — live authorization and non-destructive branch admission

Baseline: merged lot 23, 807c478f50238b7ecf8e36f4cfbdd0e01fb0f0db.
The product counter-audit and personal multi-chat roadmap identify real product
qualification and private-context re-admission as residual P0 work. This lot
addresses specific source-reviewed defects, not a claim of a new complete
end-to-end quality audit.

## Defects and repairs

* Project policy was read from the admission lock and cached workspace objects.
  A live project policy is now read from the authoritative store before intake,
  context assembly, recall, cognitive passes, main calls/continuations and
  postprocessing. Admission is an upper bound: a tightening refuses a pending
  run; a widening does not add memory until the next admission. The worker and
  multi-chat restrictions are retained.
* Revocation/correction of a recalled memory, modification of biography,
  archived historical receipts, hidden/changed original transcript messages,
  changed source revisions and revoked/foreign attachments now block further
  dispatch. The fence emits a typed reason without source contents. Public
  project-source IDs cannot be admitted outside their project; attachments,
  project sources, project metadata and connections read the current store
  rather than relying on a warmed process cache.
* A previously materialized connection cannot keep dispatching after its
  configured revision is changed or disabled. The raw configured endpoint
  is compared rather than the adapter's default expanded endpoint.
* The run currently uses its conversation owner's identity; admitting a
  different project member as that owner is refused. Shared-project members
  may still create their own conversations. Shared reads retain existing ACL.
* Edit and regenerate preflight the same admission path and validate ceilings
  before hiding existing messages. Regeneration checkpoints now point at the
  original visible user anchor. No claim of atomic cross-process branch
  transaction or rollback after a database write failure.
* Retained private prompts still fail closed after uncertain restart. New
  public-context recovery requires exact transcript digests. No replay of
  old tool effects; no retroactive revocation of a request already sent.

## Qualification

Use real service entry points and capture actual provider payloads. Mutate
policy/biography/memory/transcript/attachment/connection between admission,
context assembly and dispatch; check zero new provider calls, typed denial,
no hidden lineage on bad edit/regen, no policy widening within a turn.
PostgreSQL tests use two composed server instances and actual durable
stores. No paid inference or external request. The source review does not
prove semantic answer quality or remote-provider availability.

## Remaining work

No universal proof of revocation for every derived artifact, remote connector,
preexisting summary or historical assistant text. The guard checks known
receipts and source scope at call boundaries, not an atomic transaction with
a remote provider. A source may be revoked after a request has been sent.
Legacy retained private contexts are not silently re-admitted. A full
user-journey acceptance matrix and matched raw-model versus harness quality,
latency and cost assessment remain separate work; live calls require owner
opt-in.
