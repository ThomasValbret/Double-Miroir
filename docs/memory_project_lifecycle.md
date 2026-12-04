# Lot 19 — Memory and conversation lifecycle

- Owner-operated archive/restore and scope moves use version checks and profile mutation advisory locks. Archived rows retain their identity, content and provenance and are not ordinary retrieval candidates.
- Explicit management uses GET /memories?manage=1 with scope, project_id, conversation_id, status, q, offset and limit. POST /memories/{id}/lifecycle accepts action, version and optional destination. Forgotten rows are not returned by the management view.
- Source-derived memories cannot leave their source project or thread. Explicit owner-authored records can move across accessible destinations. A conflicting subject is refused, not overwritten.
- Old locations and lifecycle history are retained. Automatic extraction of the same stable subject in a former location is suppressed. Historical cross-thread recall is conservatively disabled while a profile has archived/moved memories, until source-level redaction is available. Subject matching is not a semantic privacy guarantee; existing source messages remain available to their authorized reader.
- Conversation archival excludes the thread from ordinary lists and automatic historical retrieval. Explicit restore is required for new turns; an active run blocks archival. Empty durable threads alone can be moved by API. Archived threads are not deleted.
- UI: project, scope, thread, state, query, pagination; full content and provenance; archive/restore/move/forget. Conversation archive filter in sidebar.
- PostgreSQL tests use independent service instances and no live inference. Browser controls require interactive qualification.
