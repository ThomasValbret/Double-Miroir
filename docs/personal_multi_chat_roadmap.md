# Product extension: personal controls and multi-model conversation

User mandate 4 Dec 2026 after merged PR #49 (729818f). This is an implementation
roadmap, not a claim that all capabilities already work. No paid inference for
qualification unless the owner explicitly decides otherwise.

## Existing foundation

Shared global memory, project/inherit/off scope, recall/extraction and corpus
selection, profile instructions, provider connection/model, Auto/Rapide/
Approfondi, inherited/custom output ceilings are implemented. The provider
pack constrains effective effort and capacity. These are regression sentinels.

## Lot 18 — personal controls and accounting (this branch)

Separate profile biography and FX rate from inferred memories and user
instructions. Revision-CAS settings in PostgreSQL, separate per-thread
editable pure system prompt, temperature, input cap and context cap.
No save button: text debounced, numeric controls on change, flush before
send. The default pure prompt remains the catalog; tools, platform policy,
provider adaptation, context and memory remain host-owned. Thread settings
freeze at admission; context cap only narrows declared provider capacity;
prompt cap applies to prepared main body including continuations, not every
auxiliary request. Biography is explicit user data in ordinary owner chats
that admit profile memory; no implicit extraction from it, no temporary or
restricted worker injection. Profile-specific scope and CAS prevent
accidental disclosure/overwrite. Existing API/mission work must not widen
rights. Unknown model defaults remain unknown; temperature default shown is
the harness value rather than an invented vendor default.

Record completed/failed CallPort attempts as SQL journal metadata with no
raw prompt, no content and no credentials. Sum per conversation, including
hidden/superseded turns and auxiliary calls, without adding the legacy main
usage event a second time. Historical runs without call records have partial
coverage via their old run.usage events. Missing counters or tariff are
unknown, not zero. Cached input is a separately reported subset where the
provider counts it that way; cache creation separately. Per-provider
normalization/pricing remains an estimate (not a billing invoice). FX is
a dated owner-supplied USD/EUR multiplier for now; no fabricated exchange
rate; display four decimals and show USD when EUR unavailable. Later add
optional cached dated official FX and provider-specific input/output/cache
tariffs. Uncertain billing after crash cannot be reconstructed without the
provider usage API. Calls not attributed to a run (some background jobs)
cannot be attributed to a conversation. A journal failure is logged and
must not replay the inference.

Persist a multi-chat configuration with stable slots, names, unique colors,
exact transport/model/effort, independent prompt/limits and an ordered
1–7-slot cycle; 2–5 participants. Validate the actual transports on save.
Configuration only, no execution claim. Participation index records actual
main-model calls, never mere configured participants; historical backfill
from completed runs with main usage receipts. Generic OpenAI-compatible
connection families coalesce independent of URL/key; official OpenAI stays
separate. No provider-specific recall yet.

## Lot 19 — memory and project lifecycle

* Archive/restore memory without purging its provenance; exclude archive
  from recall/extraction/index and prevent unsolicited resurrection.
* Move memory explicitly between profile/project/thread, with current
  owner authorization and destination membership. Use revision CAS and
  preserve source scope/provenance; refuse collisions and revoked sources.
  Copy only with explicit request; forgetting remains separate.
* Add scope/status/project filters, full content and origin, project
  memory tab, explicit source selection and inspection. Archive/restore
  conversations; moving a conversation between projects must not silently
  expose old documents, runs, memory or artifacts. Plan a migration preview,
  preserve prior ACL and immutable evidence links; deny unsupported moves.
* Test cross-profile, same/other project, archived/forgotten, corrections,
  reindexing, reopen/restart, concurrent extraction and conflict.

## Lot 20 — precise provider controls

Capability matrix per model and actual adapter: temperature, top-p, top-k,
penalties, seed, reasoning effort/budget, max prompt, context, output.
Do not pass unsupported wire keys. Validate incompatible combinations
(e.g. thinking and temperature). Measure the exact serialized native
request and use the same options for continuation. Model defaults from
declared packs or explicit discovery, otherwise label unknown. Store
per-thread per-model settings by connection/model identity; user may
reset to inherited settings. Autosave revisions, validate actual effective
settings and no silent widening. Add strict HTTP endpoint fixture tests.

## Lot 21 — real multi-chat runtime

Dedicated durable conversation mode, not legacy debate and not mission.
Persist participant slot IDs and immutable cycle revision, execution cursor,
one user message per cycle and one actual run per scheduled speaker. No fake
user messages for each speaker: extend common admission to accept a real
existing user anchor and typed prior speaker transcript. Bind exact transport
and effort for each speaker. Provider/model adapters serialize distinct
speaker attribution portably; previous model text is untrusted transcript,
not authority. One execution lease per conversation/cycle, CAS cursor, budget
per participant and global cycle, stop on cancellation, ambiguous external
call or missing terminal receipt, no replay after crash. Each participant can
use only explicitly authorized tools; begin text-only with native search/tools
as a separate gated extension. User can stop/intervene; plan changes take
effect on next cycle. Same SSE journal and message/attachment/artifact stores.
Require actual 2 distinct mock transport calls, ordered 7 interventions,
repeat participant, interruption/restart, no double billing, no fake message,
bounded budgets and ACL test. Persist attribution (slot ID and run ID), not
infer by model display name; account for auxiliary calls under the initiating
slot with actual provider breakdown.

## Lot 22 — four memory policies, isolation

- shared: regular global/project policy, all participants; no automatic
  sharing beyond admitted scope or granting data transfer to another provider.
- provider: join conversation_provider_participation against owner/project,
  selected family, active archive policy and revocations. Provider-specific
  learned memory must carry real source run/provider family; no ambient
  global inferred-memory fallback. Group generic OpenAI-compatible types.
  Avoid historic association granting access to another project's private data.
- biography: profile biography only (plus current transcript and explicitly
  selected sources), no inferred memory recall/extraction.
- fresh: no biography or prior memory, current conversation transcript only,
  no durable learned-memory writes by default.
All policies apply to memory.recall, intake, context, auxiliaries, compaction,
postprocessing, resume and archives, not just prompt text. A multi-provider
conversation intentionally shares the current transcript across configured
destinations; warn before first send and require explicit choice. Project
off/ACL remain upper bound. Test sentinel leaks between modes/providers,
provider switches, temporary/archived threads and revocation.

## Lot 23 — multi-chat graphical surface and end-to-end acceptance

Left navigation "Chat multi-tour", top-left participant rows (plus, max 5),
color chooser, effort and model; editable seven-step order below. Under
each row horizontal tokens input/output/cache and estimated EUR, separate
by participant even for same model. Central color-backed named bubbles,
stream actual speaker, progress cursor, stop and user intervention.
Right collapsed-by-default panel with participant selector and actual
defaults/knobs, automatic revision saves. Settings persist on reload;
don't launch a cycle when merely editing. Reuse normal composer and sources
rather than a second unrelated frontend. Browser test two transports with
different colors and shared transcript, four memory modes, 7-step cycle,
reconnect, stop, counters and exact provider payload. Live qualification
only as an explicit opt-in after offline checks.

## Acceptance

No promise of quality gain based on plumbing. Keep a single normal chat
orchestration path; preserve earlier CI, strict adapter fixtures and
durable tool receipts. Do not mark the configuration endpoint as functional
multi-chat execution. Update this roadmap by evidence rather than by a
checkbox declaring unfinished items implemented.
