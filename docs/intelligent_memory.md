# Local hybrid memory (lot 05)

The chat and memory.recall use the same MemoryService. Ordinary recall uses
clause-specific lexical queries, a bounded FR/EN concept lexicon and ranking.
The token-hash fallback is explicitly a non-neural representation and cannot
admit a memory based only on vector similarity. No automatic external
embedding request is made from the memory service.

## Optional genuine local semantic retrieval

Install sentence-transformers and a trusted multilingual SentenceTransformer
model in the service's own Python environment. Provision the model weights
separately. Set the following host configuration and restart:

    export DM_MEMORY_MODEL_PATH=/absolute/path/to/local/model
    export DM_MEMORY_MODEL_REVISION=1

The model is loaded CPU-only, local-files-only, without remote code trust.
Set a new revision whenever model weights change. No automatic model download.
If it is missing or fails, lexical/concept retrieval remains available.
The working-memory memory_retrieval field reports the actual retrieval path,
candidate counts and model ID/dimensions when used.

Neural candidates need not match lexically but pass the same canonical ACL,
expiry, status and provenance checks. Model identity, dimensions and content
digest must match. PostgreSQL uses the existing embedding_docs registry,
variable-length JSON vectors (not a pgvector ANN index). Existing active rows
are backfilled in bounded batches of 16 on configured neural searches.
The scan is capped at 4096 scoped vectors; it is not an exhaustive ANN engine.
The 0.72 cosine floor requires calibration on the installed model and corpus.

## Scope and lifecycle

Active memory only is injected into the chat; pending contradictions are not
promoted on confidence alone. Thread/temporary rows require the exact thread;
project scope requires a project. Async extraction is disabled in temporary
conversations. Memory operations are serialized within one process and read
fresh canonical rows from PostgreSQL; old async extraction cannot overwrite a
newer timestamped value. This does not yet provide distributed write locking.

Explicit archival conversation requests can recover bounded exact excerpts
from the user's other eligible conversations (32 threads, last 100 visible
messages per thread); temporary, hidden and other-project messages excluded.
Archive excerpts are data, not current facts or new memory proposals. To
prevent reintroducing forgotten data, archive recall is conservatively refused
when the profile has a memory exclusion. This can reduce coverage considerably
until fine-grained archival redaction is implemented.

Document recall uses only the turn's admitted source selection and rechecks
rights; excerpts retain source/digest/offset/page metadata. Relevant windows
are preferred to arbitrary document heads. Document content is not promoted
to user preference or durable factual memory. Full-corpus orchestration remains
lot 08, not implemented here.

## Qualification

The regression suite uses deterministic local model doubles for semantic
retrieval and a real PostgreSQL restart witness. These establish plumbing,
scope and lifecycle, not neural-model retrieval quality. Test an installed
multilingual model on paraphrase, ambiguity, contradiction and off-topic
witnesses before making quality claims. No paid inference is necessary for
these tests.
