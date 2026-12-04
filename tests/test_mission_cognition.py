from uuid import uuid4

import pytest

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.app.run.mission_cognition import AuxiliaryCall, validate_dependencies
from double_miroir.domain.errors import DomainError, VersionConflictError


def test_dependencies_are_topologically_ordered():
    a = Objective(task="a", criterion="a")
    b = Objective(task="b", criterion="b", depends_on=[0])
    validate_dependencies([a, b])
    for deps in ([1], [-1], [0, 0]):
        with pytest.raises(ValueError):
            validate_dependencies([a, b.model_copy(update={"depends_on": deps})])


def test_plan_requires_explicit_cognitive_budget():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        MissionSpec(conversation_id=uuid4(), goal="test", provider="mock-alpha",
                    max_cost_usd=1, planning_slots=2)


def setup_mission():
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    a = compose_service(database_url=dsn)
    owner, _ = a.bootstrap_profile(email=f"cognition-{uuid4()}@localhost", display_name="Cognition")
    conv = a.create_conversation(profile_id=owner.id)
    spec = MissionSpec(conversation_id=conv.id, goal="Write and check a short text",
        provider="mock-alpha", max_cost_usd=1, planning_slots=2, cognition_budget_usd=0.2,
        max_aux_calls=4)
    svc = MissionService(a)
    return dsn, a, owner, svc, spec


def fake_completion(monkeypatch, app, payload):
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.app.telemetry.call_port import CallRecord
    import json
    original = app.call_port.complete
    def complete(provider, request, **kwargs):
        if not kwargs["phase"].startswith("mission."):
            return original(provider, request, **kwargs)
        assert request.tools is None
        return CompletionResult(text=json.dumps(payload)), CallRecord(
            phase=kwargs["phase"], provider=provider.pack.provider,
            model=provider.pack.model, cost_usd=0.001)
    monkeypatch.setattr(app.call_port, "complete", complete)


def test_postgres_plan_proposal_is_not_authority_and_survives_restart(monkeypatch):
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, spec = setup_mission()
    fake_completion(monkeypatch, app, {"rationale": "sequence", "objectives": [
        {"task": "draft", "criterion": "short", "specialty": "writing"},
        {"task": "check", "criterion": "clear", "depends_on": [0]}]})
    m = svc.create(owner.id, spec)
    assert m.status == "planning"
    proposed = svc.tick(owner.id, m.id, launch=False)
    assert proposed.proposed_plan and not proposed.run_ids and proposed.cursor == 0
    assert proposed.auxiliary[0].status == "complete"
    assert proposed.reserved_cost_usd == 0.05
    b = MissionService(compose_service(database_url=dsn))
    assert b.tick(owner.id, m.id, launch=False) == proposed
    with pytest.raises(VersionConflictError):
        b.approve_plan(owner.id, m.id, proposed.revision - 1)
    ready = b.approve_plan(owner.id, m.id, proposed.revision)
    assert ready.status == "ready" and ready.spec.objectives[1].depends_on == [0]
    assert ready.plan_revision == 1 and not ready.run_ids


def test_postgres_invalid_plan_does_not_dispatch_or_repeat(monkeypatch):
    dsn, app, owner, svc, spec = setup_mission()
    fake_completion(monkeypatch, app, {"rationale": "bad", "objectives": [
        {"task": "a", "criterion": "a", "depends_on": [1]},
        {"task": "b", "criterion": "b"}]})
    m = svc.create(owner.id, spec)
    bad = svc.tick(owner.id, m.id, launch=False)
    assert bad.auxiliary[0].status == "invalid" and bad.proposed_plan is None
    assert svc.tick(owner.id, m.id, launch=False) == bad
    assert not bad.run_ids
    with pytest.raises(DomainError):
        svc.approve_plan(owner.id, m.id, bad.revision)


def test_postgres_specialist_is_advice_not_new_user_mandate(monkeypatch):
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short", specialty="writing")]})
    fake_completion(monkeypatch, app, {"advice": "candidate wording", "limitations": "not evidence"})
    m = svc.create(owner.id, spec)
    advised = svc.specialist(owner.id, m.id, m.revision)
    assert advised.auxiliary[0].status == "complete"
    started = svc.tick(owner.id, m.id, launch=False)
    assert started.status == "running"
    run = app.get_run(started.active_run_id)
    cp = app.chat_store.get_run_checkpoint(run.checkpoint_id)
    assert cp.working_memory["mission_advice"]["result"]["advice"] == "candidate wording"
    assert "candidate wording" not in run.goal
    assert run.budget.max_cost_usd == 0.8
    list(app.stream_run(run.id))
    work = app.orchestrator.working_memory(run.id)
    assert any(m.get("layer") == "mission_advice" and "candidate wording" in m["content"]
               for m in work["provider_messages"])


def test_postgres_review_exact_quote_and_opt_in(monkeypatch):
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short")]})
    m = svc.create(owner.id, spec)
    review = svc.drive(owner.id, m.id)
    assert review.status == "review"
    run = app.get_run(review.active_run_id)
    message = svc._message(review, run)
    fake_completion(monkeypatch, app, {"verdict": "pass", "quote": message.content[:30], "reason": "text only"})
    reviewed = svc.review(owner.id, m.id, review.revision)
    assert reviewed.status == "review" and not reviewed.acquired
    assert reviewed.auxiliary[-1].status == "complete"
    accepted = svc.accept(owner.id, m.id, reviewed.revision, "checked")
    assert accepted.status == "complete"


def test_postgres_pending_cognition_never_replayed():
    dsn, app, owner, svc, spec = setup_mission()
    m = svc.create(owner.id, spec)
    pending = svc._save(m, auxiliary=[AuxiliaryCall(role="plan", cursor=0,
        plan_revision=0, reserved_cost_usd=0.05)], reserved_cost_usd=0.05)
    assert svc.tick(owner.id, m.id, launch=False) == pending
    with pytest.raises(DomainError):
        svc.propose(owner.id, m.id, pending.revision)


def test_postgres_forged_review_quote_never_accepted(monkeypatch):
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short", text_only=True)],
        "auto_review_text": True})
    fake_completion(monkeypatch, app, {"verdict": "pass", "quote": "FORGED-WITNESS-xyz", "reason": "claimed"})
    m = svc.create(owner.id, spec)
    result = svc.drive(owner.id, m.id)
    assert result.status == "review" and result.auxiliary[-1].status == "invalid"
    assert not result.acquired
    assert svc.tick(owner.id, m.id) == result


def test_postgres_opt_in_text_review_advances(monkeypatch):
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.app.telemetry.call_port import CallRecord
    import json
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short", text_only=True),
                       Objective(task="check", criterion="clear", text_only=True, depends_on=[0])],
        "auto_review_text": True})
    original = app.call_port.complete
    def complete(provider, request, **kwargs):
        if kwargs["phase"] != "mission.review":
            return original(provider, request, **kwargs)
        payload = json.loads(request.messages[-1]["content"])
        return CompletionResult(text=json.dumps({"verdict": "pass", "quote": payload["candidate"][:10],
            "reason": "text only"})), CallRecord(phase=kwargs["phase"], provider=provider.pack.provider,
            model=provider.pack.model, cost_usd=0.001)
    monkeypatch.setattr(app.call_port, "complete", complete)
    m = svc.create(owner.id, spec)
    result = svc.drive(owner.id, m.id, max_runs=2)
    assert result.status == "complete" and len(result.acquired) == 2
    assert all(w.accepted_by == "model_review" for w in result.acquired)
    assert len(result.run_ids) == 2 and result.reserved_cost_usd <= spec.max_cost_usd


def test_postgres_review_never_certifies_external_effect(monkeypatch):
    from double_miroir.domain.receipts import EffectClass
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short")]})
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(app.stream_run(started.active_run_id))
    key = f"{started.active_run_id}:effect"
    app.tools.ledger.begin(idempotency_key=key, tool_name="external-witness",
        effect_class=EffectClass.WRITE_EXTERNAL, payload={})
    app.tools.ledger.complete(key, response={"ok": True})
    review = svc.tick(owner.id, m.id)
    assert review.status == "review"
    assert svc.review(owner.id, m.id, review.revision) == review
    assert not review.auxiliary


def test_postgres_manual_plan_fallback_preserves_slots(monkeypatch):
    dsn, app, owner, svc, spec = setup_mission()
    fake_completion(monkeypatch, app, {"rationale": "invalid", "objectives": []})
    m = svc.create(owner.id, spec)
    bad = svc.tick(owner.id, m.id, launch=False)
    assert bad.auxiliary[-1].status == "invalid"
    with pytest.raises(DomainError):
        svc.revise(owner.id, m.id, bad.revision, [Objective(task="one", criterion="one")])
    ready = svc.revise(owner.id, m.id, bad.revision,
        [Objective(task="one", criterion="one"), Objective(task="two", criterion="two")])
    assert ready.status == "ready" and ready.reserved_cost_usd == bad.reserved_cost_usd


def test_postgres_read_tool_witness_is_not_auto_accepted(monkeypatch):
    from double_miroir.domain.receipts import EffectClass
    dsn, app, owner, svc, spec = setup_mission()
    spec = MissionSpec.model_validate({**spec.model_dump(), "planning_slots": 0,
        "objectives": [Objective(task="draft", criterion="short", text_only=True)],
        "auto_review_text": True})
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(app.stream_run(started.active_run_id))
    run = app.get_run(started.active_run_id)
    key = f"{run.id}:read-witness"
    app.tools.ledger.begin(idempotency_key=key, tool_name="read-witness",
        effect_class=EffectClass.READ, payload={})
    app.tools.ledger.complete(key, response={"ok": True})
    message = svc._message(started, run)
    fake_completion(monkeypatch, app, {"verdict": "pass", "quote": message.content[:10], "reason": "text only"})
    result = svc.tick(owner.id, m.id)
    assert result.status == "review" and not result.auxiliary
    result = svc.review(owner.id, m.id, result.revision)
    assert result.status == "review" and not result.acquired
