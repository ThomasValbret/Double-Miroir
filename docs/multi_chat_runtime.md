# Lot 21 — durable sequential multi-chat

The owner creates an empty conversation and saves a 2–5-participant topology with a 1–7-slot order. Only `fresh` memory mode is accepted in this lot; the four-policy semantics are lot 22. Start requires an explicit transcript-sharing acknowledgement and a cycle-wide USD ceiling. Participant budgets (default USD 1 each) and output caps are independent, with a cycle cap as an upper bound. These are conservative estimates, not provider invoices. Unknown tariffs/usage stop the sequence.

API:
- GET/PATCH `/conversations/{id}/multi-chat` (configuration, revision CAS).
- POST `/conversations/{id}/multi-chat/cycles` with `cycle_id` (client UUID), `config_revision`, `content`, `max_cost_usd`, `consent_share_transcript:true`.
- GET the collection or a cycle URL `.../cycles/{cycle_id}` for immutable config, cursor, step receipts, actual per-participant counters.
- POST cycle URL with `revision`, `action:pause|resume|stop`; optional `intervention` on resume from PAUSED creates a real user message. Pause is a speaker-boundary pause; stop cancels the in-flight run. Resume after process restart is explicit; no autonomous startup scan.
- Each actual speaker run has the normal run event SSE and a journal attribution receipt; assistant messages expose `speaker`. No fake user turns. No new UI in this lot.

One PostgreSQL advisory lock per cycle driver; one active cycle per thread; revisions guard state transitions. Persist ADMITTING before run creation and attach run receipt before inference. Uncertain admission is not retried. A linked run is recovered via the common run executor and its checkpoint/recovery boundaries. The next speaker is admitted only after the committed assistant and explicit terminal receipt with known usage. Never restart a terminal cycle or replay a previous speaker. Ordinary send/edit/regenerate rejected in dedicated multi-chat threads. A stopped cycle remains inspectable.

Text-only: no tools (also denied at the invoker), sources, artifacts, auxiliary calls, biography, prior cross-thread memory or project/profile instructions. Previous user and assistant messages are injected as typed, untrusted JSON with positions and persisted speaker attribution; current user anchor remains verbatim. Full transcript may exceed the context window and then refuses rather than silently dropping turns. No provider-native role assumptions. The normal context/admission/streaming pipeline and CallPort are reused.

The configuration snapshot is immutable within the cycle, including transport revision. Future configuration edits only affect the next cycle. Before each speaker the selected identity is rechecked. The driver stops on failure, uncertain billing, incompatible model/connection, or exhausted cap. If the process dies during initial anchor/step admission, explicit resume detects ambiguity; an orphaned admission may require operator reconciliation, not automatic replay. Existing per-run SSE rather than a separate cycle event stream; the graphical orchestration and memory policy controls are lots 22–23.

Offline PostgreSQL tests: 7 ordered real calls using 2 independent mock adapters, pause after first speaker, recomposition, actual user intervention, frozen order, no duplicate anchor, attribution, counters, text-only and memory isolation, stale revisions, access, cost refusal and stop before dispatch. No paid calls.
