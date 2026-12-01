# Contracts

JSON Schema contracts for events, tools, providers, and API shapes.

These schemas are the boundary between the Python control plane and future
TypeScript/React clients (or other languages). Domain code should stay aligned
with these documents; regenerate client types from here when the web UI lands.

- `api/` — Run, Message
- `events/` — RunEvent
- `tools/` — ToolDefinition
- `providers/` — CompatibilityPack
- `sources/` — Source, SourceSpan
- `artifacts/` — Artifact
- `context/` — ContextAssembly
- `sandbox/` — EnvironmentRecipe
- `memory/` — MemoryItem
- `connectors/` — Connector
- `research/` — CoverageMatrix
- `workers/` — WorkerJob
- `multimodal/` — MediaArtifact
- `collaboration/` — ProjectMembership
- `ops/` — QuotaBucket
