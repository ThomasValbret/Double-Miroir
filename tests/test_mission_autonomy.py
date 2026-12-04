"""Lot 12: real restricted ReAct workers and bounded repair, no live inference."""
import json
from uuid import uuid4

import pytest

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.app.run.mission_autonomy import WorkerTransport
from double_miroir.app.run.worker_scope import authorize_worker_tool, allowed_worker_tools
from double_miroir.app.tools.registry import ToolRegistry, ToolDefinition
from double_miroir.domain.entities import Run
from double_miroir.domain.receipts import EffectClass
from double_miroir.domain.errors import PolicyDeniedError, DomainError


def test_worker_scope_is_not_generic_read_effect_class():
    run = Run(conversation_id=uuid4(), profile_id=uuid4(), project_id=uuid4())
    work = {"command_route": f"mission-worker:public_research:{uuid4()}:0:0:0"}
    registry = ToolRegistry()
    for name in ("search.cited", "memory.recall", "research.deep"):
        registry.register(ToolDefinition(name=name, effect_class=EffectClass.READ))
    registry.register(ToolDefinition(name="code.exec", effect_class=EffectClass.WRITE_REVERSIBLE))
    assert allowed_worker_tools(work, ["memory.recall", "research.deep", "search.cited", "code.exec"], registry) == ["search.cited"]
    identity = {"run_id": str(run.id), "profile_id": str(run.profile_id),
                "project_id": str(run.project_id)}
    payload = {**identity, "query": "public question", "source": "web_public"}
    authorize_worker_tool(work, run, registry.get("search.cited"), payload)
    for name in ("memory.recall", "research.deep", "code.exec"):
        with pytest.raises(PolicyDeniedError):
            authorize_worker_tool(work, run, registry.get(name), payload)
    with pytest.raises(PolicyDeniedError):
        authorize_worker_tool(work, run, registry.get("search.cited"), {**payload, "source": "corpus"})
    with pytest.raises(PolicyDeniedError):
        authorize_worker_tool(work, run, registry.get("search.cited"), {**payload, "profile_id": str(uuid4())})
    with pytest.raises(PolicyDeniedError):
        authorize_worker_tool(work, run, ToolDefinition(name="research.evidence"),
                              {**identity, "span_id": str(uuid4())})
    registry.register(ToolDefinition(name="search.cited", effect_class=EffectClass.WRITE_EXTERNAL))
    assert allowed_worker_tools(work, ["search.cited"], registry) == []


def test_repair_budget_requires_count_and_remaining_execution():
    from pydantic import ValidationError
    base = dict(conversation_id=uuid4(), goal="test", provider="mock-alpha", max_cost_usd=1,
                objectives=[Objective(task="one", criterion="one")])
    for changes in ({"max_repairs": 1}, {"repair_budget_usd": 0.1},
                    {"max_repairs": 1, "repair_budget_usd": 0.9, "cognition_budget_usd": 0.2}):
        with pytest.raises(ValidationError):
            MissionSpec(**base, **changes)


def _setup(project=False):
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    app = compose_service(database_url=dsn)
    owner, _ = app.bootstrap_profile(email=f"autonomy-{uuid4()}@localhost", display_name="Autonomy")
    p = app.create_project(owner_profile_id=owner.id, name="Test", instructions="PRIVATE_PROJECT_SENTINEL") if project else None
    conv = app.create_conversation(profile_id=owner.id, project_id=p.id if p else None)
    return dsn, app, owner, conv, MissionService(app)


def _stream_text(text):
    from double_miroir.adapters.providers.base import StreamChunk
    yield StreamChunk(text=text, index=0)
    yield StreamChunk(text="", index=1, done=True, usage={"output_tokens": 2}, finish_reason="stop")


def test_postgres_worker_distinct_provider_and_context_isolation(monkeypatch):
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.domain.entities import MessageRole
    dsn, app, owner, conv, svc = _setup(project=True)
    app.workspace.append_message(conversation_id=conv.id, actor=owner.id,
                                 role=MessageRole.USER, content="PRIVATE_HISTORY_SENTINEL")
    observed = []
    def worker(self, messages, **kwargs):
        observed.append((messages, kwargs))
        yield from _stream_text("worker result")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    spec = MissionSpec(conversation_id=conv.id, goal="PRIVATE_MISSION_SENTINEL", provider="mock-alpha",
        worker_transport=WorkerTransport(provider="mock-beta"), max_cost_usd=1,
        objectives=[Objective(task="Produce a short draft", criterion="clear", worker_mode="text",
                             text_only=True, exact_output="worker result")])
    m = svc.create(owner.id, spec)
    assert m.worker_binding.provider == "mock-beta"
    done = svc.drive(owner.id, m.id)
    assert done.status == "complete" and len(observed) == 1
    run = app.get_run(done.run_ids[0])
    assert run.provider == "mock-beta"
    messages, opts = observed[0]
    blob = json.dumps(messages)
    for sentinel in ("PRIVATE_PROJECT_SENTINEL", "PRIVATE_HISTORY_SENTINEL", "PRIVATE_MISSION_SENTINEL"):
        assert sentinel not in blob
    assert "Produce a short draft" in blob and not opts["tools"]
    work = app.orchestrator.working_memory(run.id)
    assert work["memory_policy"]["mode"] == "off"
    assert not work["memory_recalled"] and not work["canvas_pins"] if "canvas_pins" in work else not work["memory_recalled"]
    assert not any(e.event_type == "run.postprocess" for e in app.events_since(run.id))


def test_postgres_public_worker_executes_only_announced_public_search(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.adapters.providers.base import StreamChunk, ToolCallDelta
    from double_miroir.app.tools.wire import to_wire_name
    dsn, app, owner, conv, svc = _setup()
    calls, messages_seen = [], []
    def search(payload):
        calls.append(payload.copy())
        return {"ok": True, "hits": [{"title": "Public fixture", "excerpt": "public result"}]}
    app.tools.registry.register(app.tools.registry.get("search.cited"), search)
    def worker(self, messages, **kwargs):
        messages_seen.append(messages)
        if len(messages_seen) == 1:
            yield StreamChunk(text="", index=0, done=True, finish_reason="tool_calls",
                usage={"output_tokens": 10}, tool_calls=[
                    ToolCallDelta(id="public-1", name=to_wire_name("search.cited"),
                                  arguments=json.dumps({"query":"public query", "source":"corpus",
                                                       "profile_id":str(uuid4())})),
                    ToolCallDelta(id="denied-1", name=to_wire_name("memory.recall"),
                                  arguments=json.dumps({"query":"private"}))])
        else:
            yield from _stream_text("Public fixture was consulted; no verified citation.")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    spec = MissionSpec(conversation_id=conv.id, goal="public research", provider="mock-alpha", max_cost_usd=1,
        objectives=[Objective(task="Find public information", criterion="consult a source", worker_mode="public_research")])
    m = svc.create(owner.id, spec)
    review = svc.drive(owner.id, m.id)
    assert review.status == "review"
    assert len(calls) == 1 and calls[0]["source"] == "web_public"
    assert calls[0]["query"] == "public query" and calls[0]["profile_id"] == str(owner.id)
    run = app.get_run(review.active_run_id)
    obs = app.orchestrator.working_memory(run.id)["tool_observations"]
    assert any(o["tool"] == "search.cited" and o["ok"] for o in obs)
    assert any(o["refused"] for o in obs)
    assert "public result" in json.dumps(messages_seen[-1])
    assert not review.acquired


def test_postgres_repair_has_new_identity_and_budget_and_survives_restart(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.app.compose import compose_service
    dsn, app, owner, conv, svc = _setup()
    seen = []
    def worker(self, messages, **kwargs):
        seen.append(messages)
        yield from _stream_text("wrong" if len(seen) == 1 else "right")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    spec = MissionSpec(conversation_id=conv.id, goal="Produce right", provider="mock-alpha",
        max_cost_usd=1, max_repairs=2, repair_budget_usd=0.4,
        objectives=[Objective(task="Produce a result", criterion="exact",
                              worker_mode="text", text_only=True, exact_output="right")])
    m = svc.create(owner.id, spec)
    queued = svc.drive(owner.id, m.id)
    assert queued.status == "ready" and queued.detail == "repair_queued"
    assert len(queued.repairs) == 1 and not queued.acquired
    assert queued.reserved_cost_usd == pytest.approx(0.6)
    b = MissionService(compose_service(database_url=dsn))
    done = b.drive(owner.id, m.id)
    assert done.status == "complete" and len(set(done.run_ids)) == 2
    assert done.acquired[0].run_id == done.run_ids[1]
    assert done.repairs[0].run_id == done.run_ids[0]
    assert done.reserved_cost_usd == pytest.approx(0.8)
    assert "previous_excerpt" in json.dumps(seen[1]) and "wrong" in json.dumps(seen[1])
    assert b.tick(owner.id, m.id) == done


def test_postgres_stagnation_stops_before_third_run(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    dsn, app, owner, conv, svc = _setup()
    def worker(self, messages, **kwargs):
        yield from _stream_text("same wrong candidate")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    spec = MissionSpec(conversation_id=conv.id, goal="Produce right", provider="mock-alpha",
        max_cost_usd=1, max_repairs=3, repair_budget_usd=0.3,
        objectives=[Objective(task="Produce a result", criterion="exact",
                              worker_mode="text", text_only=True, exact_output="right")])
    m = svc.create(owner.id, spec)
    result = svc.drive(owner.id, m.id, max_runs=5)
    assert result.status == "review" and result.detail == "repair_stagnation_identical_candidate"
    assert len(result.run_ids) == 2 and len(result.repairs) == 1
    assert svc.tick(owner.id, m.id) == result


def test_postgres_external_receipt_prevents_repair(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    dsn, app, owner, conv, svc = _setup()
    def worker(self, messages, **kwargs):
        yield from _stream_text("wrong")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    spec = MissionSpec(conversation_id=conv.id, goal="Produce right", provider="mock-alpha",
        max_cost_usd=1, max_repairs=1, repair_budget_usd=0.2,
        objectives=[Objective(task="Produce a result", criterion="exact",
                              worker_mode="text", text_only=True, exact_output="right")])
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(app.stream_run(started.active_run_id))
    key = f"{started.active_run_id}:external-effect"
    app.tools.ledger.begin(idempotency_key=key, tool_name="external-witness",
        effect_class=EffectClass.WRITE_EXTERNAL, payload={})
    app.tools.ledger.complete(key, response={"ok": True})
    result = svc.tick(owner.id, m.id)
    assert result.status == "review" and not result.repairs and len(result.run_ids) == 1


def test_postgres_semantic_rejection_rechecks_new_candidate(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.app.telemetry.call_port import CallRecord
    dsn, app, owner, conv, svc = _setup()
    generated = []
    def worker(self, messages, **kwargs):
        generated.append(messages)
        yield from _stream_text("bad" if len(generated) == 1 else "better")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    def complete(provider, request, **kwargs):
        candidate = json.loads(request.messages[-1]["content"])["candidate"]
        return CompletionResult(text=json.dumps({"verdict": "fail" if candidate == "bad" else "pass",
            "quote": candidate, "reason": "criterion review"})), CallRecord(
            phase=kwargs["phase"], provider=provider.pack.provider, model=provider.pack.model, cost_usd=0.001)
    monkeypatch.setattr(app.call_port, "complete", complete)
    spec = MissionSpec(conversation_id=conv.id, goal="Improve", provider="mock-alpha",
        max_cost_usd=1, max_repairs=1, repair_budget_usd=0.2,
        cognition_budget_usd=0.2, max_aux_calls=2, auto_review_text=True,
        objectives=[Objective(task="Produce a result", criterion="style", worker_mode="text", text_only=True)])
    m = svc.create(owner.id, spec)
    result = svc.drive(owner.id, m.id, max_runs=2)
    assert result.status == "complete" and len(result.repairs) == 1
    assert [a.objective_attempt for a in result.auxiliary] == [0, 1]
    assert result.acquired[0].accepted_by == "model_review"
    assert result.reserved_cost_usd == pytest.approx(1.0)
