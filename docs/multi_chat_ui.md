# Lot 23 — multi-chat in the shared SPA

The left-side configuration is attached to a dedicated durable conversation.
Create a new multi-chat from Chat, choose 2–5 actual connection/model pairs,
names and distinct colors, and order 1–7 interventions. Auto-save CAS
configuration; an invalid or conflicting save blocks the next dispatch.
Native settings are resolved against the real transport; pure system prompt,
cost ceiling, output ceiling, context/input and supported native knobs are
per slot. The right panel defaults closed; changing model resets only the
model-specific knobs, not the participant identity or prompt.

The shared composer starts an explicitly authorized cycle; no separate fake
chat or generated user messages. Current transcript and memory transfer
require affirmative consent. Existing selected, parsed project attachments
can be explicitly ticked for the cycle, with separate document consent;
the durable source/attachment digest, version, rights and selection are
rechecked at admission, passage retrieval and dispatch. No automatic document
inheritance; no unlinked/foreign/revoked or unparsed sources; no image/audio
or external tools. Historical multi-chat assistant excerpts from document-
backed runs are excluded rather than silently replaying private document data.
Already shared transcript cannot be retroactively redacted.

The cycle strip shows actual committed steps and terminal state; polling is
read-only and uses existing SSE journal for the current speaker. Multi-chat
SSE reconnect never starts an executor; explicit resume after interruption.
Pause, stop, and user intervention are explicit revisioned commands. Named
color-coded messages reflect immutable run/slot attribution, even after
configuration edits. Cumulative receipts across cycles by participant, not
model name, with unknown counters shown as unknown and dated configured EUR
conversion to four decimals. Costs estimates, not invoices.

Tests: existing runtime and memory tests, new HTTP/PG read-only stream,
source consent/revocation and cumulative accounting tests, Chromium with
actual 7-slot alternation, pause/reload/intervention, all four memory modes,
stop, persisted settings, per-slot counters and mobile width. No paid calls.
Live provider qualification still requires owner opt-in.
