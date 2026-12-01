"""Deep durable research — coverage, contradictions, stop criteria, cost controls."""

__all__ = ["DeepResearchService", "DeepResearchResult"]


def __getattr__(name: str):
    if name in {"DeepResearchService", "DeepResearchResult"}:
        from double_miroir.app.research.deep_search import DeepResearchResult, DeepResearchService

        return {
            "DeepResearchService": DeepResearchService,
            "DeepResearchResult": DeepResearchResult,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
