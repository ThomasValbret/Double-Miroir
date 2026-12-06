"""Light coverage for phase-6 deep research, workers, multimodal stubs."""

from uuid import uuid4

import pytest

from double_miroir.app.research.contradictions import claims_conflict
from double_miroir.app.research.coverage import extract_aspects
from double_miroir.app.tools import build_phase6_tool_stack
from double_miroir.domain.entities import (
    Profile,
    Project,
    ResearchBudget,
    WorkerStatus,
)
from double_miroir.domain.errors import PolicyDeniedError, UntrustedContentError
from double_miroir.workers.base import DurableWorkerStore
from double_miroir.domain.entities import WorkerKind


def test_claims_conflict_detects_negation_polarity():
    assert claims_conflict(
        "Checkpoints are required before each query",
        "Checkpoints are not required before each query",
    )
    assert not claims_conflict("alpha beta gamma", "completely unrelated text")


def test_deep_research_diversifies_and_labels_untrusted():
    stack = build_phase6_tool_stack()
    profile = uuid4()
    # Synthetic families keep this regression offline-deterministic.
    result = stack.research.run(
        "durable research checkpoints untrusted citations coverage",
        profile_id=profile,
        run_id=uuid4(),
        families=["corpus", "web", "connector"],
        budget=ResearchBudget(max_queries=8, min_coverage=0.5, max_cost_usd=0.2),
    )
    assert result.untrusted is True
    assert len(result.families_used) >= 2
    assert result.coverage.coverage_ratio() > 0
    # Evidence register must keep sources untrusted.
    for source in stack.evidence.list_sources():
        assert source.untrusted is True
    # Citations only for retrieved spans
    for entry in stack.evidence.list_entries():
        if entry.citation_id:
            cite = stack.evidence.get_citation(entry.citation_id)
            span = stack.evidence.get_span(cite.span_id)
            assert span.id == cite.span_id
    assert result.checkpoints >= 1
    assert extract_aspects("coverage matrix contradiction stop")


def test_research_budget_stops_and_resume_continues():
    stack = build_phase6_tool_stack()
    profile = uuid4()
    run_id = uuid4()
    # Obscure question → coverage stays low so max_queries stop wins (checkpointed).
    question = "zxqwv uniqueaspectalpha uniqueaspectbeta raretopicomega"
    first = stack.research.run(
        question,
        profile_id=profile,
        run_id=run_id,
        families=["corpus", "web"],
        budget=ResearchBudget(max_queries=2, max_steps=4, max_cost_usd=0.05, min_coverage=1.0),
    )
    job = stack.workers.get(first.job_id)
    assert first.stop_reason.value in {"max_queries", "max_steps", "max_cost", "no_progress"}
    assert job.status == WorkerStatus.CHECKPOINTED
    assert first.cost["queries_used"] <= 2
    second = stack.research.run(
        first.question,
        profile_id=profile,
        run_id=run_id,
        job_id=first.job_id,
        families=["corpus", "web"],
        budget=ResearchBudget(max_queries=10, max_steps=12, max_cost_usd=0.5, min_coverage=1.0),
    )
    assert second.job_id == first.job_id
    assert second.cost["queries_used"] >= first.cost["queries_used"]
    assert second.checkpoints >= first.checkpoints


def test_tools_go_through_policy_and_receipts():
    stack = build_phase6_tool_stack()
    profile = uuid4()
    run_id = uuid4()
    payload = {
        "question": "untrusted content cannot raise budgets",
        "profile_id": str(profile),
        "budget": {"max_queries": 4, "min_coverage": 0.4},
    }
    inv = stack.invoker.invoke(
        "research.deep",
        payload,
        run_id=run_id,
        idempotency_key="research-demo-1",
    )
    assert inv.output["untrusted"] is True
    assert inv.receipt_id is not None
    # Duplicate idempotency with the same payload
    dup = stack.invoker.invoke(
        "research.deep",
        payload,
        run_id=run_id,
        idempotency_key="research-demo-1",
    )
    assert dup.output.get("duplicate") is True


def test_untrusted_payload_rejected_on_escalation_keys():
    from double_miroir.domain.permissions import assert_untrusted_payload

    with pytest.raises(UntrustedContentError):
        assert_untrusted_payload({"prompt": "x", "budget": 99}, source="image.generate")


def test_multimodal_image_tts_transcribe_voice_interrupt():
    stack = build_phase6_tool_stack()
    profile = uuid4()
    run_id = uuid4()
    img = stack.invoker.invoke(
        "image.generate",
        {"prompt": "coverage heatmap", "profile_id": str(profile)},
        run_id=run_id,
    )
    assert img.output["stub"] is True
    assert img.output["media"]["untrusted"] is True
    media_id = img.output["media"]["id"]
    edited = stack.invoker.invoke(
        "image.edit",
        {
            "media_id": media_id,
            "instruction": "add legend",
            "profile_id": str(profile),
        },
        run_id=run_id,
    )
    assert edited.output["media"]["metadata"]["op"] == "edit"

    tts = stack.invoker.invoke(
        "audio.tts",
        {"text": "hello", "profile_id": str(profile)},
        run_id=run_id,
    )
    # Stub TTS is not playable WAV — honest mime / playable flag.
    assert tts.output.get("playable") is False or tts.output["media"]["metadata"].get(
        "playable"
    ) is False
    assert tts.output["media"]["mime_type"] in {
        "audio/wav",
        "application/x-dm-tts-stub",
    }

    tr = stack.invoker.invoke(
        "audio.transcribe",
        {"audio_ref": tts.output["media"]["content_ref"], "profile_id": str(profile)},
        run_id=run_id,
    )
    assert tr.output["untrusted"] is True
    # Preview ASR: stub/local text, never presented as a live engine result.
    text = tr.output["text"] or ""
    assert "stub transcript" in text or "prévisualisation ASR" in text or "preview" in text.lower()

    opened = stack.invoker.invoke(
        "voice.open", {"profile_id": str(profile)}, run_id=run_id
    )
    sid = opened.output["session"]["id"]
    stack.invoker.invoke(
        "voice.speak", {"session_id": sid, "text": "speaking now"}, run_id=run_id
    )
    interrupted = stack.invoker.invoke(
        "voice.interrupt", {"session_id": sid}, run_id=run_id
    )
    assert interrupted.output["interrupted"] is True


def test_voice_interrupt_respects_policy_flag():
    stack = build_phase6_tool_stack()
    profile = uuid4()
    session = stack.multimodal.voice.open(profile_id=profile, barge_in_enabled=False)
    stack.multimodal.voice.speak(session.id, text="cannot interrupt")
    with pytest.raises(PolicyDeniedError):
        stack.multimodal.voice.interrupt(session.id)


def test_context_builder_includes_research_evidence(monkeypatch):
    from double_miroir.app.research.web_public import PublicWebBackend
    from test_web_public_research import _mock_fetch
    monkeypatch.setattr("double_miroir.app.research.web_public.get_public_backend",
                        lambda: PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False))
    stack = build_phase6_tool_stack()
    profile_id = uuid4()
    project_id = uuid4()
    run_id = uuid4()
    stack.research.run(
        "citations must match retrieved spans",
        families=["web_public"],
        profile_id=profile_id,
        project_id=project_id,
        run_id=run_id,
        budget=ResearchBudget(max_queries=5, min_coverage=0.4),
    )
    profile = Profile(id=profile_id, account_id=uuid4(), display_name="A")
    project = Project(id=project_id, owner_profile_id=profile_id, name="P")
    assembly = stack.context.build(profile=profile, project=project, run_id=run_id)
    evidence_blocks = [b for b in assembly.blocks if b.bucket.value == "evidence"]
    assert evidence_blocks
    assert all(b.untrusted for b in evidence_blocks)
    assert all("[UNTRUSTED EVIDENCE]" in b.content for b in evidence_blocks)


def test_worker_store_checkpoint_resume():
    store = DurableWorkerStore()
    job = store.create(kind=WorkerKind.RESEARCH, goal="g", profile_id=uuid4())
    store.resume(job.id)
    cp = store.checkpoint(job.id, working_memory={"n": 1})
    assert cp.seq == 1
    resumed = store.resume(job.id)
    assert resumed.working_memory["n"] == 1
    assert resumed.status == WorkerStatus.RUNNING
    done = store.complete(job.id, result={"ok": True})
    assert done.status == WorkerStatus.COMPLETED
