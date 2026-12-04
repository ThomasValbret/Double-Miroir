"""Project corpus: bounded ingestion, lexical index, budgeted retrieval + phases LLM."""

from double_miroir.app.corpus.phases import (
    CorpusPhaseRunner,
    measure_semantic_recall_witness,
    measure_vector_vs_lexical,
)
from double_miroir.app.corpus.service import (
    CorpusService,
    CorpusHit,
    CoverageReport,
    DocumentStatus,
)

__all__ = [
    "CorpusService",
    "CorpusHit",
    "CoverageReport",
    "DocumentStatus",
    "CorpusPhaseRunner",
    "measure_vector_vs_lexical",
    "measure_semantic_recall_witness",
]
