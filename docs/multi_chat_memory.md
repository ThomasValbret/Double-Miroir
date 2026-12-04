# Lot 22 — four memory policies

All modes require transcript-sharing consent. Shared/provider/biography also
require explicit `consent_share_memory:true` on cycle start, persisted with
the immutable configuration. Older fresh checkpoints retain fresh behavior.
Provider mode never includes biography. Project off disables reads, biography
and writes regardless of mode; project-only excludes profile data. The live
project policy and owner ACL are checked at context assembly, before dispatch,
and before extraction commit. A policy change during admission refuses the run
rather than widening a frozen scope.

Shared: authorized global/project/thread active memories, including explicit
user-authored memories and learned memories with verifiable source run and
exact cited message. Provider: same project/scope checks plus actual successful
main participation for the selected provider family and exact source run and
message. A configured participant is not provenance. Generic OpenAI-compatible
families coalesce, official OpenAI stays distinct. Neither provider-specific
learned items nor private project provenance laundered into a global row enter
shared recall. Legacy inferred rows without verifiable provenance are excluded
from multi-chat recall (ordinary chat retains its normal policy).

Biography: explicit profile biography only, when project scope permits.
Fresh: no biography/learned recall/extraction. All four modes share the current
thread transcript by explicit consent; changing mode cannot erase prior text or
already transmitted requests. Historical excerpt recall only on an explicit
historical request, from completed, nonarchived, nontemporary source runs with
actual participation; provider mode filters source run family, not entire
mixed-provider conversations. Fresh/biography source cycles never qualify.
Existing profile-wide exclusion barrier after forget/archive/move applies to
historical excerpts. Revocation of an admitted item/source or biography fails
closed before dispatch; retained private contexts are not replayed after crash.

Shared/provider extraction: existing grounded extractor on the actual user
anchor only, using the same participant provider, before terminal receipt.
Conditional on durable signal and existing enable_async_memory flag; bounded
by remaining cost/context/steps, one attempt per anchor/family (shared once).
Provider-only learned subjects have separate namespace and provenance and are
excluded from normal/shared retrieval; explicit management remains possible.
Project-derived extraction is conservatively project-scoped. No extraction of
assistant or recalled text. Uncertain extraction is never replayed, and the
call is counted under the actual participant. No tools, selected documents,
remote search, compaction, other auxiliary calls or artifact operations in the
multi-chat engine yet; direct memory tool invocation remains denied. Local
candidate filtering follows the existing bounded SQL/vector retrieval, so
large mixed-family candidate sets may reduce recall coverage (no unsafe
fallback). Source/provenance checks are not a semantic proof of every claim.

Qualification is offline: compare captured provider messages, source receipts,
all modes, explicit consent, provider switching, private project/archived/
forgotten/unverified source, project off, live recheck, separate learned
subjects and extraction accounting. No paid calls.
