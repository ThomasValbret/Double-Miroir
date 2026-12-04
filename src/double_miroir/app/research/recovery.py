"""Pertinence-first recovery — LLM only gets what is relevant *and* needs judgment.

Personal-use research: crawl/search already retrieved pages. This layer:

1. Scores passages for relevance to the question (lexical / aspect overlap).
2. Settles strong hits deterministically (no model needed to "find" them again).
3. Drops noise (below relevance floor) from the model path entirely.
4. Packs into ``for_llm`` / ``llm_residual`` only the residual that is still
   pertinent but non-deterministic: contradictions, ambiguous-but-relevant
   passages, open aspects, synthesis.

No content censorship: filtering is pertinence + capability, not policy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from double_miroir.domain.entities import (
    CoverageAspect,
    CoverageCellStatus,
    CoverageMatrix,
    ResearchContradiction,
)


_STOP = frozenset(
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
        "le",
        "la",
        "les",
        "un",
        "une",
        "des",
        "du",
        "de",
        "et",
        "ou",
        "que",
        "qui",
        "dans",
        "pour",
        "par",
        "sur",
        "avec",
        "est",
        "sont",
    }
)


def tokenize(text: str) -> set[str]:
    return {
        t
        for t in re.findall(r"[A-Za-zÀ-ÿ0-9_]{3,}", (text or "").lower())
        if t not in _STOP
    }


def overlap_score(query_tokens: set[str], text: str) -> float:
    if not query_tokens:
        return 0.0
    words = tokenize(text)
    if not words:
        return 0.0
    return len(query_tokens & words) / float(len(query_tokens))


@dataclass
class ResolvedFact:
    """Lexically selected evidence candidate, not an established fact."""

    uri: str
    title: str
    excerpt: str
    score: float
    aspect_keys: list[str] = field(default_factory=list)
    reason: str = "token_overlap"
    span_id: str | None = None
    citation_id: str | None = None
    provider: str | None = None
    depth: int | None = None
    stub: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "title": self.title,
            "excerpt": self.excerpt[:500],
            "score": round(self.score, 4),
            "aspect_keys": self.aspect_keys,
            "reason": self.reason,
            "span_id": self.span_id,
            "citation_id": self.citation_id,
            "provider": self.provider,
            "depth": self.depth,
            "stub": self.stub,
            "untrusted": True,
        }


@dataclass
class ResidualItem:
    """Material the model must judge — determinism stopped here."""

    kind: str
    hint: str
    passages: list[dict[str, Any]] = field(default_factory=list)
    aspect_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "hint": self.hint,
            "passages": self.passages,
            "aspect_keys": self.aspect_keys,
            "untrusted": True,
        }


@dataclass
class RecoveryBundle:
    question: str
    resolved: list[ResolvedFact] = field(default_factory=list)
    residual: list[ResidualItem] = field(default_factory=list)
    sources_index: list[dict[str, Any]] = field(default_factory=list)
    covered_aspects: list[str] = field(default_factory=list)
    open_aspects: list[str] = field(default_factory=list)
    strong_threshold: float = 0.45
    weak_threshold: float = 0.15

    def deterministic_payload(self) -> dict[str, Any]:
        return {
            "mode": "deterministic_recovery",
            "question": self.question,
            "resolved_facts": [f.as_dict() for f in self.resolved],
            "covered_aspects": self.covered_aspects,
            "sources_index": self.sources_index,
            "note": (
                "Passages candidats sélectionnés lexicalement, pas des faits vérifiés. "
                "Relire les spans et vérifier chaque affirmation."
            ),
        }

    def relevant_sources(self) -> list[dict[str, Any]]:
        """Sources worth keeping — resolved facts + residual passages only."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for fact in self.resolved:
            key = fact.uri.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            out.append(fact.as_dict())
        for item in self.residual:
            for passage in item.passages:
                uri = str(passage.get("uri") or "")
                key = uri.rstrip("/") if uri else str(passage.get("source_id") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "uri": uri,
                        "title": passage.get("title") or "",
                        "excerpt": passage.get("excerpt") or passage.get("claim") or "",
                        "score": passage.get("score"),
                        "reason": passage.get("reason") or item.kind,
                        "span_id": passage.get("span_id"),
                        "citation_id": passage.get("citation_id"),
                        "untrusted": True,
                        "relevant": True,
                    }
                )
        return out

    def fact_ledger(self, *, excerpt_chars: int = 160, limit: int = 12) -> list[dict[str, Any]]:
        """Compact ledger of auto-relevant facts — pointers + short clip."""
        out: list[dict[str, Any]] = []
        for fact in self.resolved[:limit]:
            clip = fact.excerpt[:excerpt_chars]
            if len(fact.excerpt) > excerpt_chars:
                clip = clip.rstrip() + "…"
            out.append(
                {
                    "uri": fact.uri,
                    "title": fact.title,
                    "score": round(fact.score, 4),
                    "aspect_keys": fact.aspect_keys,
                    "span_id": fact.span_id,
                    "citation_id": fact.citation_id,
                    "clip": clip,
                    "verification": "candidate_only",
                    "stub": fact.stub,
                }
            )
        return out

    def llm_residual_payload(
        self, *, compact: bool = True, passage_chars: int = 220, max_passages: int = 8
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for item in self.residual:
            row = item.as_dict()
            if compact:
                clipped = []
                for p in row.get("passages") or []:
                    p2 = dict(p)
                    for key in ("excerpt", "claim"):
                        if key in p2 and isinstance(p2[key], str) and len(p2[key]) > passage_chars:
                            p2[key] = p2[key][:passage_chars].rstrip() + "…"
                    clipped.append(p2)
                    if len(clipped) >= max_passages:
                        break
                row["passages"] = clipped
            items.append(row)
        return {
            "mode": "relevant_residual_only",
            "instruction": (
                "Budget contexte serré : trancher uniquement ce résidu pertinent. "
                "Les passages candidats auto-scorés sont dans fact_ledger (clips), non vérifiés. "
                "Pour plus de texte : research.evidence(span_id=…). "
                "Ne pas redemander le crawl brut."
            ),
            "open_aspects": self.open_aspects,
            "items": items,
            "resolved_fact_refs": [
                {
                    "uri": f.uri,
                    "title": f.title,
                    "span_id": f.span_id,
                    "citation_id": f.citation_id,
                    "score": round(f.score, 4),
                    "aspect_keys": f.aspect_keys,
                }
                for f in self.resolved[:12]
            ],
        }

    def for_llm(self) -> dict[str, Any]:
        """Primary payload for provider / ReAct — pertinence only, compact."""
        return {
            "ok": True,
            "untrusted": True,
            "for_llm": self.llm_residual_payload(compact=True),
            "fact_ledger": self.fact_ledger(),
            "deterministic_summary": {
                "resolved_count": len(self.resolved),
                "covered_aspects": self.covered_aspects,
            },
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "deterministic": self.deterministic_payload(),
            "llm_residual": self.llm_residual_payload(compact=False),
            "relevant_sources": self.relevant_sources(),
            "fact_ledger": self.fact_ledger(),
            "stats": {
                "resolved_count": len(self.resolved),
                "residual_count": len(self.residual),
                "relevant_count": len(self.relevant_sources()),
                "indexed_count": len(self.sources_index),
                "dropped_noise": max(
                    0, len(self.sources_index) - len(self.relevant_sources())
                ),
                "open_aspects": len(self.open_aspects),
                "covered_aspects": len(self.covered_aspects),
                "strong_threshold": self.strong_threshold,
                "weak_threshold": self.weak_threshold,
            },
        }


def _aspect_keys_for_text(text: str, aspects: list[CoverageAspect]) -> list[str]:
    from double_miroir.app.research.investigation import matched_aspects
    lower = (text or "").lower()
    keys: list[str] = [a.key for a in matched_aspects(text, [a for a in aspects if a.key.startswith("facet:")])]
    for aspect in aspects:
        if aspect.key.startswith("facet:"):
            continue
        if aspect.key == "aspect:overall":
            if text.strip():
                keys.append(aspect.key)
            continue
        if aspect.label.lower() in lower:
            keys.append(aspect.key)
    return keys


def _covered_keys(matrix: CoverageMatrix | None) -> set[str]:
    if matrix is None:
        return set()
    return {
        c.aspect_key
        for c in matrix.cells
        if c.status
        in {
            CoverageCellStatus.COVERED,
            CoverageCellStatus.PARTIAL,
            CoverageCellStatus.CONTRADICTED,
        }
    }


def recover_from_sources(
    question: str,
    sources: list[dict[str, Any]],
    *,
    coverage: CoverageMatrix | None = None,
    contradictions: list[ResearchContradiction] | None = None,
    strong_threshold: float = 0.45,
    weak_threshold: float = 0.15,
) -> RecoveryBundle:
    """Split retrieved sources into deterministic facts vs LLM residual."""
    aspects = list(coverage.aspects) if coverage is not None else []
    q_tokens = tokenize(question)
    covered = _covered_keys(coverage)
    required = [a for a in aspects if a.required]
    open_aspects = [a.key for a in required if a.key not in covered]

    contradicted_uris: set[str] = set()
    residual: list[ResidualItem] = []
    if contradictions:
        for c in contradictions:
            residual.append(
                ResidualItem(
                    kind="contradiction",
                    hint=(
                        "Sources en tension — arbitrer ou exposer le désaccord, "
                        "sans inventer une réconciliation absente des spans."
                    ),
                    passages=[
                        {
                            "claim": c.claim_a[:400],
                            "source_id": str(c.source_id_a),
                            "span_id": str(c.span_id_a) if c.span_id_a else None,
                        },
                        {
                            "claim": c.claim_b[:400],
                            "source_id": str(c.source_id_b),
                            "span_id": str(c.span_id_b) if c.span_id_b else None,
                        },
                    ],
                    aspect_keys=[c.aspect_key] if c.aspect_key else [],
                )
            )
            # Mark for exclusion from "resolved" when we can map ids→uri later.
            contradicted_uris.add(str(c.source_id_a))
            contradicted_uris.add(str(c.source_id_b))

    resolved: list[ResolvedFact] = []
    weak_passages: list[dict[str, Any]] = []
    sources_index: list[dict[str, Any]] = []
    id_to_uri: dict[str, str] = {}

    for src in sources:
        uri = str(src.get("uri") or "")
        title = str(src.get("title") or "")
        excerpt = str(src.get("excerpt") or "")
        sid = str(src.get("source_id") or "")
        if sid:
            id_to_uri[sid] = uri
        sources_index.append(
            {
                "uri": uri,
                "title": title,
                "source_id": sid or None,
                "span_id": src.get("span_id"),
                "citation_id": src.get("citation_id"),
                "provider": src.get("provider"),
                "family": src.get("family"),
                "depth": src.get("depth"),
                "stub": bool(src.get("stub")),
                "retrieved_at": src.get("retrieved_at"),
            }
        )
        blob = f"{title}\n{excerpt}"
        score = overlap_score(q_tokens, blob)
        aspect_keys = _aspect_keys_for_text(blob, aspects) if aspects else []
        # Overall alone does not count as a strong aspect hit.
        strong_aspects = [k for k in aspect_keys if k != "aspect:overall"]
        in_contradiction = sid in contradicted_uris

        if in_contradiction:
            weak_passages.append(
                {
                    "uri": uri,
                    "title": title,
                    "excerpt": excerpt[:400],
                    "score": round(score, 4),
                    "reason": "involved_in_contradiction",
                    "span_id": src.get("span_id"),
                    "citation_id": src.get("citation_id"),
                }
            )
            continue

        if score >= strong_threshold or strong_aspects:
            resolved.append(
                ResolvedFact(
                    uri=uri,
                    title=title,
                    excerpt=excerpt,
                    score=max(score, 0.5 if strong_aspects else score),
                    aspect_keys=aspect_keys or ["aspect:overall"],
                    reason="aspect_match" if strong_aspects else "token_overlap",
                    span_id=str(src["span_id"]) if src.get("span_id") else None,
                    citation_id=str(src["citation_id"]) if src.get("citation_id") else None,
                    provider=src.get("provider"),
                    depth=src.get("depth") if isinstance(src.get("depth"), int) else None,
                    stub=bool(src.get("stub")),
                )
            )
        elif score >= weak_threshold:
            weak_passages.append(
                {
                    "uri": uri,
                    "title": title,
                    "excerpt": excerpt[:400],
                    "score": round(score, 4),
                    "reason": "weak_overlap",
                    "span_id": src.get("span_id"),
                    "citation_id": src.get("citation_id"),
                }
            )
        # score < weak: drop from LLM path (noise); still in sources_index.

    if weak_passages:
        residual.append(
            ResidualItem(
                kind="ambiguous_evidence",
                hint=(
                    "Passages à pertinence incertaine — juger s’ils éclairent la "
                    "question ; citer uniquement les spans utiles."
                ),
                passages=weak_passages[:24],
                aspect_keys=[],
            )
        )

    if open_aspects:
        residual.append(
            ResidualItem(
                kind="open_aspects",
                hint=(
                    "Aspects requis non couverts déterministiquement — proposer "
                    "angles de recherche ou admettre le trou, sans halluciner."
                ),
                passages=[],
                aspect_keys=open_aspects,
            )
        )

    # Synthesis residual only when we have multiple resolved facts or leftovers.
    if len(resolved) >= 2 or residual:
        residual.append(
            ResidualItem(
                kind="synthesis",
                hint=(
                    "Les resolved_facts sont seulement des passages candidats. "
                    "Vérifier les affirmations, limites et contradictions sur les spans."
                ),
                passages=[],
                aspect_keys=open_aspects,
            )
        )

    # Prefer higher scores first.
    resolved.sort(key=lambda f: f.score, reverse=True)

    return RecoveryBundle(
        question=question,
        resolved=resolved,
        residual=residual,
        sources_index=sources_index,
        covered_aspects=sorted(covered),
        open_aspects=open_aspects,
        strong_threshold=strong_threshold,
        weak_threshold=weak_threshold,
    )
