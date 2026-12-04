"""Étape 10 — Consignes aux points d’appel (post-129fac8 Partie III).

Phases A–G : catalog + compilateur, version/hash/phase, FR/EN, adaptateur
versionné. Un défaut ne retouche pas toutes les phases.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.compose import compose_service
from double_miroir.app.conversation.debate import DebateTurn, moderate_debate
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.conversation.intake import _heuristic_intent, _sanitize_intent_from_message
from double_miroir.app.conversation.system_prompt import build_system_skeleton, system_prompt_meta
from double_miroir.app.modalities.evidence import format_ocr_evidence, media_evidence_meta
from double_miroir.app.prompt.catalog import (
    CATALOG,
    DEBATE_V1,
    PHASE_MAP,
    RESEARCH_PLAN_V1,
    SYSTEM_MAIN_V1,
    catalog_snapshot,
)
from double_miroir.app.prompt.compiler import PromptCompiler
from double_miroir.app.research.sources import diversify_query_plan
from double_miroir.app.telemetry.call_port import CallPort
from double_miroir.domain.entities import Profile


def test_catalog_phase_map_a_to_g():
    for phase, ids in PHASE_MAP.items():
        assert ids, phase
        for tid in ids:
            assert tid in CATALOG, f"phase {phase} missing {tid}"
            tmpl = CATALOG[tid]
            assert tmpl.version
            assert tmpl.fingerprint
            assert tmpl.target
            # Catalog targets are ``app/...`` → ``src/double_miroir/app/...``.
            path = Path("src/double_miroir") / tmpl.target
            assert path.exists(), f"{phase}/{tid} target missing: {tmpl.target} -> {path}"


def test_debate_uses_catalog_when_enabled():
    class Mod:
        pack = CompatibilityPack(
            provider="mod",
            model="m",
            capabilities=ProviderCapabilities(),
            prompt_adaptation="adapt",
        )

        def complete(self, request: CompletionRequest) -> CompletionResult:
            return CompletionResult(text="synthèse courte")

    port = CallPort()
    out = moderate_debate(
        Mod(),
        turns=[DebateTurn(provider="a", text="oui"), DebateTurn(provider="b", text="non")],
        call_port=port,
        run_id=uuid4(),
    )
    assert out.prompt_meta is not None
    assert out.prompt_meta["prompt_id"] == DEBATE_V1.id
    assert out.prompt_meta["prompt_fingerprint"] == DEBATE_V1.fingerprint
    rec = port.records()[-1]
    assert rec.prompt_id == DEBATE_V1.id
    assert rec.prompt_fingerprint == DEBATE_V1.fingerprint
    assert rec.phase == "debate.moderate"


def test_research_plan_host_carries_catalog_meta():
    plan = diversify_query_plan("latence cache redis", families=["corpus", "web"])
    assert plan
    meta = plan[0]["prompt_meta"]
    assert meta["prompt_id"] == RESEARCH_PLAN_V1.id
    assert meta["prompt_version"].startswith("10.1")
    assert meta["mode"] == "host_deterministic"
    assert "gap" in plan[0]


def test_media_evidence_marks_uncertain_no_invention():
    block = format_ocr_evidence(
        filename="scan.png",
        digest12="abc123def456",
        text="",
        ocr={
            "status": "unavailable",
            "engine": "none",
            "zones": [{"zone_id": "z1", "chars": 0, "bbox": [0, 0, 10, 10]}],
        },
    )
    assert "incertaine" in block.lower() or "zone" in block.lower()
    assert "inventer" in block.lower()
    meta = media_evidence_meta()
    assert meta["prompt_id"] in block
    assert meta["prompt_fingerprint"] in block


def test_adapter_adaptation_versioned():
    pack = CompatibilityPack(
        provider="mock-alpha",
        model="alpha-echo",
        capabilities=ProviderCapabilities(),
        prompt_adaptation="PROVIDER ADAPTATION test\n- short.",
        adaptation_version="2",
    )
    meta = pack.adaptation_meta()
    assert meta["adaptation_version"] == "2"
    assert len(meta["adaptation_fingerprint"]) == 16
    compiler = PromptCompiler()
    profile = Profile(id=uuid4(), account_id=uuid4(), display_name="P")
    pkg = compiler.compile(
        provider=pack.provider,
        model=pack.model,
        provider_adaptation=pack.prompt_adaptation,
        goal="hi",
        profile=profile,
        project=None,
        history=[],
        current_message="hi",
        adaptation_version=pack.adaptation_version,
        adaptation_fingerprint=pack.adaptation_fingerprint(),
    )
    provider_layer = next(l for l in pkg.layers if l.layer.value == "provider")
    assert f"adapt-{pack.adaptation_version}-" in provider_layer.version
    assert pack.adaptation_fingerprint() in provider_layer.version


def test_system_main_single_personality_and_meta():
    skeleton = build_system_skeleton(
        ChatInferenceConfig(),
        announced_tools=["search.cited"],
    )
    assert skeleton.count("Tu es Double-Miroir") == 1
    assert SYSTEM_MAIN_V1.fingerprint in skeleton
    meta = system_prompt_meta()
    assert meta["prompt_id"] == SYSTEM_MAIN_V1.id
    snap = {row["prompt_id"]: row for row in catalog_snapshot()}
    assert snap[SYSTEM_MAIN_V1.id]["prompt_fingerprint"] == SYSTEM_MAIN_V1.fingerprint


def test_intake_schema_host_controls_fr_en():
    fr = _heuristic_intent("Explique ce code sans le lancer")
    assert fr.effect == "negated"
    en = _heuristic_intent("Explain this code without running it")
    assert en.effect == "negated"
    from double_miroir.app.conversation.intake import IntentRoute

    dirty = IntentRoute(code=True, goal="execute", effect="explicit")
    clean = _sanitize_intent_from_message("Explain this code without running it", dirty)
    assert clean.effect == "negated"
    assert clean.code is False


def test_quality_cases_fr_en_parity():
    raw = json.loads(
        Path("tests/fixtures/prompt_quality_cases.json").read_text(encoding="utf-8")
    )
    cases = raw["cases"]
    fr = [c for c in cases if c.get("lang") == "fr"]
    en = [c for c in cases if c.get("lang") == "en"]
    assert fr and en
    assert len(en) >= 3
    # EN mirrors for premise + explain-no-execute + opinion pair.
    ids = {c["id"] for c in en}
    assert "en_explain_no_execute" in ids
    assert "en_premise_false" in ids
    # Offline: EN explain-no-execute must stay negated under heuristic.
    case = next(c for c in en if c["id"] == "en_explain_no_execute")
    intent = _heuristic_intent(case["user"])
    assert intent.effect == case["expect"]["effect"]


def test_callport_records_prompt_meta_for_debate_and_catalog_ids():
    """CallPort meta ids must be in the catalog snapshot (no free-form orphans)."""
    known = {row["prompt_id"] for row in catalog_snapshot()}
    assert DEBATE_V1.id in known
    assert RESEARCH_PLAN_V1.id in known
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    svc = compose_service(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email=f"e10-{uuid4().hex[:6]}@ex.com", display_name="E10")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping prompt meta",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    mains = [r for r in svc.call_port.records() if r.phase.startswith("main")]
    assert mains
    for r in mains:
        if r.prompt_id:
            assert r.prompt_id in known
            assert r.prompt_fingerprint
            assert r.prompt_version
