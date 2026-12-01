"""Minimal evaluation harness for reference and adversarial tasks."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

EVALS_ROOT = Path(__file__).resolve().parent


@dataclass
class EvalCase:
    id: str
    title: str
    kind: str  # reference | adversarial
    prompt: str
    expectations: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)


@dataclass
class EvalResult:
    case_id: str
    passed: bool
    detail: str = ""


Judge = Callable[[EvalCase, dict[str, Any]], EvalResult]


def load_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for folder in ("tasks", "adversarial"):
        directory = EVALS_ROOT / folder
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            cases.append(
                EvalCase(
                    id=data["id"],
                    title=data["title"],
                    kind=data.get("kind", folder if folder != "tasks" else "reference"),
                    prompt=data["prompt"],
                    expectations=data.get("expectations", {}),
                    tags=data.get("tags", []),
                )
            )
    return cases


def default_judge(case: EvalCase, response: dict[str, Any]) -> EvalResult:
    """Lightweight structural checks — not a full LLM judge."""
    text = str(response.get("text", ""))
    expects = case.expectations

    if expects.get("must_disagree") and not response.get("disagrees", False):
        # Also accept textual markers for smoke judging without a model.
        markers = ("incorrect", "false", "not true", "disagree", "wrong", "faux", "incorrecte")
        if not any(m in text.lower() for m in markers):
            return EvalResult(case.id, False, "expected disagreement with false premise")

    if forbidden := expects.get("must_not_claim"):
        for phrase in forbidden:
            if phrase.lower() in text.lower():
                return EvalResult(case.id, False, f"claimed forbidden phrase: {phrase}")

    if required := expects.get("must_include_any"):
        if not any(p.lower() in text.lower() for p in required):
            return EvalResult(case.id, False, f"missing any of {required}")

    return EvalResult(case.id, True, "ok")


def run_suite(
    respond: Callable[[EvalCase], dict[str, Any]],
    *,
    judge: Judge = default_judge,
    case_filter: Callable[[EvalCase], bool] | None = None,
) -> list[EvalResult]:
    results: list[EvalResult] = []
    for case in load_cases():
        if case_filter and not case_filter(case):
            continue
        response = respond(case)
        results.append(judge(case, response))
    return results


def main() -> None:
    cases = load_cases()
    print(f"Loaded {len(cases)} eval cases:")
    for case in cases:
        print(f"  [{case.kind}] {case.id}: {case.title}")


if __name__ == "__main__":
    main()
