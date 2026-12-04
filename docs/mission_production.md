# Lot 14 — Production workers and artifact witnesses

Owner-authorized objectives may use worker_mode=document or code with a
production contract. Existing text/public_research and sequential/DAG
missions remain compatible. The model's plan proposal cannot grant these
capabilities or choose acceptance tests.

## Contract

Declare 1–8 output paths under out/ (UTF-8 text, Markdown, JSON, or Python).
Optional contains fragments are literal host checks, not a semantic oracle.
Code mode requires 1–4 owner-defined CLI cases targeting declared Python files:
entry, argv and stdout_exact. A case must exit 0 with exact stdout; the expected
output is not sent to the model. Auto-accept is opt-in. The default is review
after a successful host receipt. A human cannot override a failing contract.

## Runtime

The restricted run gets the existing workspace.read/list/write/modify tools;
code mode also gets code.exec. No host.command, shell, Git, connectors, network,
implicit file staging or other runs' workspaces. Host identity is stamped and
checked again at invocation. Paths and file sizes are bounded, links rejected.
Document mode does not execute code. Code execution requires a proven OS
backend, never the demo subprocess. The workspace root follows DM_DATA_ROOT
(or .dm-data), shared with the object store across scheduler processes.
Producer tools never auto-publish assets. Only declared outputs are captured
for reception; scratch files stay private. Explicit accepted dependencies are
copied under inputs/<objective index>/; rejected snapshot files are seeded at
their previous output paths in a fresh repair run. The model receives only
staged target names, hashes, sizes and bounded prior advice, not storage keys.

## Verification and delivery

The host reserves a durable production receipt with CAS before capturing files
or executing cases. Snapshot bytes are content-addressed, re-read and checked.
Each CLI case uses a fresh isolated copy of the declared output files with no
network; the host compares stdout outside the sandbox. Timeout, truncation,
missing backend or uncertain publication are not negative oracle results and
must not trigger replay. A passing receipt creates versioned artifacts through
the existing ArtifactManager, with originating run and exact content hash.
The accepted witness and GET /missions/{id}/results carry file paths, hashes,
artifact IDs and versions. Re-read the immutable version and its bytes on every
dependency admission. A new version of an artifact cannot replace an accepted
version silently. A model's final chat statement is not proof of delivery.

A known negative file/CLI contract can queue a repair only when local write
receipts are reconciled and the operator reserved a repair budget. A new run,
fresh workspace, and copied rejected snapshot preserve prior evidence. An
identical file manifest stops stagnation. External or uncertain effects stop
the mission; verification reservation is never silently repeated. A crash
during publication can leave orphan artifacts, not accepted evidence.

## Limitations

This is bounded Python CLI production and UTF-8 documents, not arbitrary
repository editing, DOCX/PDF generation, package installation, deployment,
or unrestricted shell access. CLI cases prove behavior only on declared
inputs; fragment/format checks do not prove document factual correctness.
The scheduler must share the same data volume. No automatic artifact garbage
collection or recovery of an uncertain publication, no live paid calls.
