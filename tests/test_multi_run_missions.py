"""Mission state is independent of the run and durable across composition."""
from uuid import uuid4

import pytest

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError, VersionConflictError


def test_missions_require_durable_storage():
    from double_miroir.app.conversation.service import ConversationService
    with pytest.raises(DomainError, match="PostgreSQL"):
        MissionService(ConversationService())


def test_mission_spec_rejects_empty_plan_and_nonfinite_budget():
    from pydantic import ValidationError
    base = dict(conversation_id=uuid4(), goal="test", provider="mock-alpha", max_cost_usd=1)
    with pytest.raises(ValidationError):
        MissionSpec(**base, objectives=[])
    base["max_cost_usd"] = float("nan")
    with pytest.raises(ValidationError):
        MissionSpec(**base, objectives=[Objective(task="one", criterion="operator")])


def _setup():
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    a = compose_service(database_url=dsn)
    owner, _ = a.bootstrap_profile(email=f"mission-{uuid4()}@localhost", display_name="Mission")
    conv = a.create_conversation(profile_id=owner.id)
    spec = MissionSpec(conversation_id=conv.id, goal="Two objectives", provider="mock-alpha",
        max_cost_usd=1, objectives=[Objective(task="First", criterion="Review first response"),
                                   Objective(task="Second", criterion="Review second response")])
    return dsn, a, owner, conv, spec


def test_postgres_mission_two_runs_restart_and_review():
    from double_miroir.app.compose import compose_service
    dsn, a, owner, conv, spec = _setup()
    m = MissionService(a).create(owner.id, spec)
    first = MissionService(a).drive(owner.id, m.id)
    assert first.status == "review" and first.cursor == 0
    assert len(first.run_ids) == 1 and first.reserved_cost_usd == 0.5
    b = compose_service(database_url=dsn)
    svc = MissionService(b)
    stored = svc.get(owner.id, m.id)
    assert stored == first
    with pytest.raises(VersionConflictError):
        svc.accept(owner.id, m.id, first.revision - 1, "stale")
    ready = svc.accept(owner.id, m.id, first.revision, "First response verified")
    assert ready.status == "ready" and ready.acquired[0].run_id == first.run_ids[0]
    revised = svc.revise(owner.id, m.id, ready.revision,
                         [Objective(task="Second revised", criterion="Review second response")])
    assert revised.plan_revision == 1 and revised.spec.objectives[0].task == "First"
    second = svc.drive(owner.id, m.id)
    assert second.status == "review" and len(set(second.run_ids)) == 2
    assert second.reserved_cost_usd == 1
    done = svc.accept(owner.id, m.id, second.revision, "Second response verified")
    assert done.status == "complete" and len(done.acquired) == 2
    assert svc.tick(owner.id, m.id) == done


def test_postgres_mission_reservation_is_not_replayed(monkeypatch):
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    attempts = []
    def fail(**kwargs):
        attempts.append(kwargs)
        raise RuntimeError("interrupted admission")
    monkeypatch.setattr(a, "send_message", fail)
    reserved = svc.tick(owner.id, m.id)
    assert reserved.status == "dispatching" and len(attempts) == 1
    assert svc.tick(owner.id, m.id) == reserved
    assert len(attempts) == 1
    with pytest.raises(DomainError, match="Reconcile"):
        svc.cancel(owner.id, m.id)


def test_postgres_mission_scope_and_cas():
    from double_miroir.app.compose import compose_service
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    other, _ = a.bootstrap_profile(email=f"other-{uuid4()}@localhost", display_name="Other")
    with pytest.raises(NotFoundError):
        svc.get(other.id, m.id)
    with pytest.raises(IsolationError):
        svc.create(other.id, spec)
    b = MissionService(compose_service(database_url=dsn))
    cancelled = b.cancel(owner.id, m.id)
    assert cancelled.status == "cancelled"
    with pytest.raises(VersionConflictError):
        svc._save(m, status="dispatching")
    assert svc.tick(owner.id, m.id).status == "cancelled"


def test_postgres_mission_never_accepts_failed_run(monkeypatch):
    from double_miroir.domain.states import RunState
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    a.orchestrator.advance(started.active_run_id, RunState.FAILED)
    blocked = svc.tick(owner.id, m.id)
    assert blocked.status == "blocked" and blocked.cursor == 0
    assert not blocked.acquired
    assert svc.tick(owner.id, m.id) == blocked


def test_postgres_mission_waits_for_finalization_and_never_replays(monkeypatch):
    from double_miroir.domain.states import RunState
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(a.stream_run(started.active_run_id))
    run = a.get_run(started.active_run_id)
    assert run.state == RunState.COMPLETE and run.assistant_message_id is not None
    a.chat_store.upsert_run(run.model_copy(update={"assistant_message_id": None}))
    assert svc.tick(owner.id, m.id, launch=False).status == "running"
    a.chat_store.upsert_run(run)
    assert svc.tick(owner.id, m.id, launch=False).status == "review"


def test_postgres_mission_pending_effect_blocks_acceptance():
    from double_miroir.domain.receipts import EffectClass
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(a.stream_run(started.active_run_id))
    a.tools.ledger.begin(idempotency_key=f"{started.active_run_id}:uncertain",
        tool_name="external-witness", effect_class=EffectClass.WRITE_EXTERNAL, payload={})
    result = svc.tick(owner.id, m.id, launch=False)
    assert result.status == "blocked" and result.detail == "effect_reconciliation_required"
    assert result.cursor == 0 and not result.acquired


def test_postgres_mission_exact_output_review_is_recoverable():
    dsn, a, owner, conv, spec = _setup()
    svc = MissionService(a)
    m = svc.create(owner.id, spec)
    started = svc.tick(owner.id, m.id, launch=False)
    list(a.stream_run(started.active_run_id))
    # Derive the deterministic mock witness, then construct the state of a
    # crash between publishing REVIEW and committing the exact acceptance.
    run = a.get_run(started.active_run_id)
    message = svc._message(started, run)
    assert message is not None
    plan = started.spec.model_copy(deep=True)
    plan.objectives[0].exact_output = message.content
    review = svc._save(started, status="review", spec=plan)
    recovered = svc.tick(owner.id, m.id, launch=False)
    assert recovered.cursor == 1 and recovered.status == "ready"
    assert recovered.acquired[0].accepted_by == "exact_output"
    assert recovered.acquired[0].content_hash
