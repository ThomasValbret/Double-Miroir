"""Lot 13: persistent DAG, actual concurrent streams, restart and scheduler."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from uuid import uuid4

import pytest

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.app.run.mission_dag import DagSlot, runnable_indices
from double_miroir.domain.errors import DomainError, VersionConflictError


def obj(task, output=None, deps=()):
    return Objective(task=task, criterion="produce the requested result", worker_mode="text",
                     text_only=True, exact_output=output, depends_on=list(deps))


def test_dag_edges_require_accepted_slots():
    plan = [obj("a"), obj("b"), obj("join", deps=[0, 1])]
    slots = [DagSlot(index=i) for i in range(3)]
    assert runnable_indices(plan, slots) == [0, 1]
    slots[0].status = "review"
    slots[1].status = "accepted"
    assert runnable_indices(plan, slots) == []
    slots[0].status = "accepted"
    assert runnable_indices(plan, slots) == [2]


def test_dag_requires_explicit_restricted_plan():
    from pydantic import ValidationError
    base = dict(conversation_id=uuid4(), goal="test", provider="mock-alpha", max_cost_usd=1)
    with pytest.raises(ValidationError):
        MissionSpec(**base, dag_parallelism=2, objectives=[Objective(task="a", criterion="a")])
    with pytest.raises(ValidationError):
        MissionSpec(**base, auto_schedule=True, objectives=[obj("a")])
    with pytest.raises(ValidationError):
        MissionSpec(**base, dag_parallelism=2, planning_slots=2, cognition_budget_usd=.2)


def setup(plan, **kwargs):
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    app = compose_service(database_url=dsn)
    owner, _ = app.bootstrap_profile(email=f"dag-{uuid4()}@localhost", display_name="DAG")
    conv = app.create_conversation(profile_id=owner.id)
    spec = MissionSpec(conversation_id=conv.id, goal="DAG fixture", provider="mock-alpha",
        max_cost_usd=1.2, dag_parallelism=2, objectives=plan, **kwargs)
    svc = MissionService(app)
    return dsn, app, owner, svc, svc.create(owner.id, spec)


def stream_text(text):
    from double_miroir.adapters.providers.base import StreamChunk
    yield StreamChunk(text=text, index=0)
    yield StreamChunk(text="", index=1, done=True, usage={"output_tokens": 2}, finish_reason="stop")


def worker_goal(messages):
    return next(m["content"] for m in reversed(messages) if m.get("role") == "user")


def test_postgres_dag_parallel_streams_and_join_dependencies(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    barrier = Barrier(2, timeout=15)
    seen = []
    lock = Lock()
    dsn, app, owner, svc, m = setup([obj("branch A", "RESULT_A"), obj("branch B", "RESULT_B"),
                                     obj("join branches", "JOINED", [0, 1])])
    def worker(self, messages, **kwargs):
        goal = worker_goal(messages)
        with lock:
            seen.append((goal, json.dumps(messages)))
        if "branch A" in goal or "branch B" in goal:
            barrier.wait()
            yield from stream_text("RESULT_A" if "branch A" in goal else "RESULT_B")
        else:
            assert "RESULT_A" in json.dumps(messages) and "RESULT_B" in json.dumps(messages)
            yield from stream_text("JOINED")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    result = svc.drive(owner.id, m.id, max_runs=3)
    assert result.status == "complete"
    assert len(result.run_ids) == 3 and len(set(result.run_ids)) == 3
    assert [s.status for s in result.dag_slots] == ["accepted"] * 3
    assert result.reserved_cost_usd == pytest.approx(1.2)
    assert len(seen) == 3 and "join branches" in seen[-1][0]
    assert all("RESULT_A" not in blob and "RESULT_B" not in blob for _, blob in seen[:2])
    report = svc.result_manifest(owner.id, m.id)
    assert [a["excerpt"] for a in report["accepted"]] == ["RESULT_A", "RESULT_B", "JOINED"]
    assert report["missing_indices"] == []


def test_postgres_dag_operator_gate_out_of_order_and_restart(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, m = setup([obj("first"), obj("independent", "ok"), obj("dependent", "ok", [0])])
    def worker(self, messages, **kwargs):
        yield from stream_text("ok")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    result = svc.drive(owner.id, m.id, max_runs=3)
    assert result.status == "review"
    assert [s.status for s in result.dag_slots] == ["review", "accepted", "ready"]
    assert result.cursor == 1 and result.acquired[0].objective_index == 1
    other = MissionService(compose_service(database_url=dsn))
    assert other.get(owner.id, m.id) == result
    with pytest.raises(DomainError):
        other.accept(owner.id, m.id, result.revision, "missing index")
    with pytest.raises(VersionConflictError):
        other.accept(owner.id, m.id, result.revision - 1, "stale", objective_index=0)
    ready = other.accept(owner.id, m.id, result.revision, "checked", objective_index=0)
    assert ready.status == "ready"
    final = other.drive(owner.id, m.id, max_runs=1)
    assert final.status == "complete" and len(final.acquired) == 3


def test_postgres_dag_concurrent_admission_is_single_reservation():
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, m = setup([obj("a"), obj("b"), obj("c")])
    other = MissionService(compose_service(database_url=dsn))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda s: s.tick(owner.id, m.id, launch=False), [svc, other]))
    stored = svc.get(owner.id, m.id)
    assert [s.status for s in stored.dag_slots] == ["running", "running", "ready"]
    assert len(stored.run_ids) == 2 and len(set(stored.run_ids)) == 2
    assert stored.reserved_cost_usd == pytest.approx(.8)


def test_postgres_missing_dispatch_is_not_replayed_but_sibling_runs(monkeypatch):
    dsn, app, owner, svc, m = setup([obj("a"), obj("b"), obj("c", deps=[0])])
    original = app.send_message
    calls = []
    def admit(**kwargs):
        calls.append(kwargs["idempotency_key"])
        if "Delegated objective 1:" in kwargs["content"]:
            raise RuntimeError("interrupted admission")
        return original(**kwargs)
    monkeypatch.setattr(app, "send_message", admit)
    first = svc.tick(owner.id, m.id, launch=False)
    assert [s.status for s in first.dag_slots] == ["dispatching", "running", "ready"]
    second = svc.tick(owner.id, m.id, launch=False)
    assert second == first and len(calls) == 2
    assert first.reserved_cost_usd == pytest.approx(.8)


def test_postgres_scheduler_opt_in_pause_resume(monkeypatch):
    from double_miroir.app.run.mission_scheduler import schedule_page
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, m = setup([obj("a", "ok"), obj("b", "ok", [0])])
    def worker(self, messages, **kwargs):
        yield from stream_text("ok")
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    # A scheduler scan cannot start an unapproved mission.
    assert svc.dag_drive(owner.id, m.id, max_runs=2, scheduled=True) == m
    armed = svc.set_schedule(owner.id, m.id, m.revision, True)
    first = svc.dag_drive(owner.id, m.id, max_runs=1, scheduled=True)
    assert first.status == "ready" and len(first.run_ids) == 1
    paused = svc.set_schedule(owner.id, m.id, first.revision, False)
    assert svc.dag_drive(owner.id, m.id, max_runs=2, scheduled=True) == paused
    other = MissionService(compose_service(database_url=dsn))
    resumed = other.set_schedule(owner.id, m.id, paused.revision, True)
    # Exercise the actual persistent scan, not just the driver.
    cursor = None
    reports = []
    for _ in range(100):
        cursor, batch = schedule_page(other, after=cursor, limit=100, max_runs=2)
        reports.extend(batch)
        if cursor is None:
            break
    assert any(p["mission_id"] == str(m.id) and p.get("status") == "complete" for p in reports)
    assert other.get(owner.id, m.id).status == "complete"


def test_postgres_dag_cancel_never_launches_pending_nodes(monkeypatch):
    dsn, app, owner, svc, m = setup([obj("a"), obj("b"), obj("c", deps=[0])])
    started = svc.tick(owner.id, m.id, launch=False)
    monkeypatch.setattr(app, "ensure_executor", lambda rid: False)
    cancelled = svc.cancel(owner.id, m.id)
    assert cancelled.dag_cancel_requested and not cancelled.schedule_enabled
    assert cancelled.dag_slots[2].status == "cancelled"
    assert len(cancelled.run_ids) == 2
    final = svc.dag_drive(owner.id, m.id, max_runs=2)
    assert final.status == "cancelled"
    assert len(final.run_ids) == 2 and not final.acquired


def test_postgres_semantic_stagnation_requires_two_witnesses(monkeypatch):
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.app.telemetry.call_port import CallRecord
    dsn, app, owner, svc, m = setup([obj("draft")], auto_review_text=True, cognition_budget_usd=.3,
        max_aux_calls=3, max_repairs=2, repair_budget_usd=.3)
    outputs = iter(["missing evidence", "evidence still absent"])
    def worker(self, messages, **kwargs):
        yield from stream_text(next(outputs))
    monkeypatch.setattr(MockAlphaProvider, "stream", worker)
    def complete(provider, request, **kwargs):
        payload = json.loads(request.messages[-1]["content"])
        earlier = payload.get("previous_rejection")
        return CompletionResult(text=json.dumps({
            "verdict": "fail", "quote": payload["candidate"], "reason": "missing evidence",
            "same_failure": bool(earlier), "previous_quote": earlier["excerpt"] if earlier else ""})), CallRecord(
            phase=kwargs["phase"], provider=provider.pack.provider, model=provider.pack.model, cost_usd=.001)
    monkeypatch.setattr(app.call_port, "complete", complete)
    final = svc.drive(owner.id, m.id, max_runs=3)
    assert final.status == "review" and len(final.run_ids) == 2
    assert final.dag_slots[0].detail == "repair_stagnation_same_failure"
    assert final.auxiliary[-1].result["same_failure"] is True
    assert not final.acquired


def test_postgres_dag_forbids_replanning_and_stale_scheduler_toggle():
    dsn, app, owner, svc, m = setup([obj("a"), obj("b")])
    with pytest.raises(DomainError):
        svc.revise(owner.id, m.id, m.revision, [obj("replacement")])
    with pytest.raises(DomainError):
        svc.propose(owner.id, m.id, m.revision)
    armed = svc.set_schedule(owner.id, m.id, m.revision, True)
    with pytest.raises(VersionConflictError):
        svc.set_schedule(owner.id, m.id, m.revision, False)
    assert armed.schedule_enabled


def test_postgres_dag_weighted_reservations_and_preapproved_transport_fallback(monkeypatch):
    from double_miroir.app.run.mission_autonomy import WorkerTransport
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    dsn, app, owner, svc, m = setup([obj("a", "ok"), obj("b", "ok")],
        dag_cost_weights=[1, 3], dag_fallback_transports=[WorkerTransport(provider="mock-beta")])
    original = app._admit_transport
    def admit(**kwargs):
        if kwargs["provider"] == "mock-alpha":
            raise DomainError("primary unavailable")
        return original(**kwargs)
    monkeypatch.setattr(app, "_admit_transport", admit)
    def worker(self, messages, **kwargs):
        yield from stream_text("ok")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    result = svc.drive(owner.id, m.id, max_runs=2)
    assert result.status == "complete" and len(result.run_ids) == 2
    assert [s.transport_index for s in result.dag_slots] == [1, 1]
    assert all(len(s.transport_switches) == 1 for s in result.dag_slots)
    runs = [app.get_run(rid) for rid in result.run_ids]
    assert all(run.provider == "mock-beta" for run in runs)
    assert [run.budget.max_cost_usd for run in runs] == pytest.approx([.3, .9])
    assert result.reserved_cost_usd == pytest.approx(1.2)


def test_postgres_dag_never_switches_after_uncertain_command(monkeypatch):
    from double_miroir.app.run.mission_autonomy import WorkerTransport
    dsn, app, owner, svc, m = setup([obj("a")],
        dag_fallback_transports=[WorkerTransport(provider="mock-beta")])
    def fail(**kwargs):
        raise RuntimeError("uncertain command")
    monkeypatch.setattr(app, "send_message", fail)
    reserved = svc.tick(owner.id, m.id, launch=False)
    assert reserved.dag_slots[0].status == "dispatching"
    assert svc.tick(owner.id, m.id, launch=False) == reserved
    assert reserved.dag_slots[0].transport_index == 0
    assert not reserved.dag_slots[0].transport_switches


def test_dag_cost_weights_are_finite_and_match_nodes():
    from pydantic import ValidationError
    base = dict(conversation_id=uuid4(), goal="test", provider="mock-alpha",
        max_cost_usd=1, dag_parallelism=2, objectives=[obj("a"), obj("b")])
    for weights in ([1], [1, 0], [1, float("inf")], [1, float("nan")]):
        with pytest.raises(ValidationError):
            MissionSpec(**base, dag_cost_weights=weights)
