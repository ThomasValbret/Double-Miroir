"""Coverage matrix helpers — diversify aspects and track evidence fill."""

from __future__ import annotations

import re
from uuid import UUID

from double_miroir.domain.entities import (
    CoverageAspect,
    CoverageCell,
    CoverageCellStatus,
    CoverageMatrix,
)


_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "is",
        "are",
        "be",
        "what",
        "how",
        "why",
        "when",
        "who",
        "which",
        "does",
        "do",
        "can",
        "should",
    }
)


def extract_aspects(question: str, *, max_aspects: int = 6) -> list[CoverageAspect]:
    """Derive required coverage facets from the research question tokens."""
    tokens = re.findall(r"[A-Za-z0-9_]{3,}", question.lower())
    seen: list[str] = []
    for tok in tokens:
        if tok in _STOPWORDS or tok in seen:
            continue
        seen.append(tok)
        if len(seen) >= max_aspects:
            break
    if not seen:
        seen = ["core"]
    aspects = [
        CoverageAspect(key=f"aspect:{tok}", label=tok, required=True) for tok in seen
    ]
    # Always include an overall facet.
    aspects.insert(
        0,
        CoverageAspect(key="aspect:overall", label="overall question", required=True),
    )
    return aspects


def empty_matrix(
    question: str,
    *,
    job_id: UUID | None = None,
    aspects: list[CoverageAspect] | None = None,
) -> CoverageMatrix:
    return CoverageMatrix(
        job_id=job_id,
        question=question,
        aspects=aspects or extract_aspects(question),
        cells=[],
    )


def mark_covered(
    matrix: CoverageMatrix,
    *,
    aspect_key: str,
    source_id: UUID,
    span_id: UUID,
    status: CoverageCellStatus = CoverageCellStatus.COVERED,
    note: str = "",
) -> CoverageMatrix:
    cells = list(matrix.cells)
    cells.append(
        CoverageCell(
            aspect_key=aspect_key,
            source_id=source_id,
            span_id=span_id,
            status=status,
            note=note,
        )
    )
    return matrix.model_copy(update={"cells": cells})


def match_aspects(text: str, aspects: list[CoverageAspect]) -> list[CoverageAspect]:
    """Return aspects whose label appears in the retrieved text."""
    lower = text.lower()
    hits: list[CoverageAspect] = []
    for aspect in aspects:
        if aspect.key == "aspect:overall":
            # Overall is covered by any non-empty retrieval.
            if text.strip():
                hits.append(aspect)
            continue
        if aspect.label.lower() in lower:
            hits.append(aspect)
    return hits
