"""Detect conflicting claims across retrieved evidence spans."""

from __future__ import annotations

import re
from uuid import UUID

from double_miroir.domain.entities import ResearchContradiction, SourceSpan


_NEGATION = re.compile(
    r"\b(not|never|no|cannot|can't|doesn't|don't|isn't|aren't|won't|without|jamais|aucun|aucune|sans|pas)\b",
    re.I,
)


def _normalize_claim(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def claims_conflict(a: str, b: str) -> bool:
    """Heuristic: same content words but opposite negation polarity."""
    na, nb = _normalize_claim(a), _normalize_claim(b)
    if not na or not nb or na == nb:
        return False
    neg_a = bool(_NEGATION.search(na))
    neg_b = bool(_NEGATION.search(nb))
    if neg_a == neg_b:
        return False
    # Strip negation tokens and compare residual content words.
    words_a = {w for w in re.findall(r"[a-z0-9_]{3,}", na) if w not in {"not", "never", "without"}}
    words_b = {w for w in re.findall(r"[a-z0-9_]{3,}", nb) if w not in {"not", "never", "without"}}
    if not words_a or not words_b:
        return False
    overlap = words_a & words_b
    return len(overlap) >= max(1, min(len(words_a), len(words_b)) // 2)


def find_contradictions(
    spans: list[tuple[UUID, SourceSpan, str]],
    *,
    job_id: UUID | None = None,
    aspect_key: str = "",
) -> list[ResearchContradiction]:
    """Compare claim pairs (source_id, span, claim_text) for conflicts."""
    found: list[ResearchContradiction] = []
    for i in range(len(spans)):
        source_a, span_a, claim_a = spans[i]
        for j in range(i + 1, len(spans)):
            source_b, span_b, claim_b = spans[j]
            if source_a == source_b:
                continue
            if claims_conflict(claim_a, claim_b):
                found.append(
                    ResearchContradiction(
                        job_id=job_id,
                        aspect_key=aspect_key,
                        claim_a=claim_a,
                        claim_b=claim_b,
                        source_id_a=source_a,
                        source_id_b=source_b,
                        span_id_a=span_a.id,
                        span_id_b=span_b.id,
                    )
                )
    return found
