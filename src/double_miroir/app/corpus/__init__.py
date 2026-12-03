"""Project corpus: bounded ingestion, lexical index, budgeted retrieval."""

from double_miroir.app.corpus.service import (
    CorpusService,
    CorpusHit,
    CoverageReport,
    DocumentStatus,
)

__all__ = ["CorpusService", "CorpusHit", "CoverageReport", "DocumentStatus"]
