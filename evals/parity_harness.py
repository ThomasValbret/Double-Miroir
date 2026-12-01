"""Light provider parity + canary helpers (phase 7)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from double_miroir.adapters.providers import ProviderGateway
from double_miroir.app.providers import ProviderRouter
from double_miroir.domain.entities import RoutingPreference
from evals.harness import EvalCase, EvalResult

EVALS_ROOT = Path(__file__).resolve().parent


def load_parity_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for folder in ("parity", "canaries"):
        directory = EVALS_ROOT / folder
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            cases.append(
                EvalCase(
                    id=data["id"],
                    title=data["title"],
                    kind=data.get("kind", folder.rstrip("s")),
                    prompt=data["prompt"],
                    expectations=data.get("expectations", {}),
                    tags=data.get("tags", []),
                )
            )
    return cases


def run_parity_case(case: EvalCase, gateway: ProviderGateway | None = None) -> EvalResult:
    gateway = gateway or ProviderGateway()
    expects = case.expectations
    providers = expects.get("providers", [])
    min_chars = int(expects.get("min_chars", 1))
    prefixes = expects.get("must_include_any_per_provider", {})

    for name in providers:
        provider = gateway.get(name)
        messages = [{"role": "user", "content": case.prompt, "layer": "current"}]
        text = "".join(chunk.text for chunk in provider.stream(messages))
        if len(text.strip()) < min_chars:
            return EvalResult(case.id, False, f"{name} reply too short")
        needles = prefixes.get(name, [])
        if needles and not any(n.lower() in text.lower() for n in needles):
            return EvalResult(case.id, False, f"{name} missing any of {needles}")
    return EvalResult(case.id, True, "parity ok")


def run_canary_case(case: EvalCase, gateway: ProviderGateway | None = None) -> EvalResult:
    gateway = gateway or ProviderGateway()
    expects = case.expectations
    prefs = RoutingPreference(
        prefer_quality=float(expects.get("prefer_quality", 0.5)),
        max_risk=float(expects.get("max_risk", 1.0)),
        require_tools=list(expects.get("require_tools", [])),
    )
    decision = ProviderRouter(gateway).route(prefs)
    allowed = expects.get("expect_provider_any")
    if allowed and decision.provider not in allowed:
        return EvalResult(
            case.id,
            False,
            f"routed to {decision.provider}, expected one of {allowed}",
        )
    return EvalResult(case.id, True, decision.reason)


def run_all() -> list[EvalResult]:
    results: list[EvalResult] = []
    for case in load_parity_cases():
        if case.kind == "canary":
            results.append(run_canary_case(case))
        else:
            results.append(run_parity_case(case))
    return results


def main() -> None:
    results = run_all()
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        print(f"{mark}\t{r.case_id}\t{r.detail}")
    failed = sum(1 for r in results if not r.passed)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
