"""A few structural invariants for ReAct, policy, and receipts."""

from uuid import uuid4

import pytest

from double_miroir.app.run import RunOrchestrator
from double_miroir.app.tools import ReceiptLedger, ToolDefinition, ToolPolicy, ToolRegistry
from double_miroir.domain.entities import Budget
from double_miroir.domain.errors import (
    IdempotencyConflictError,
    InvalidTransitionError,
    PolicyDeniedError,
    UntrustedContentError,
)
from double_miroir.domain.permissions import assert_untrusted_payload
from double_miroir.domain.receipts import EffectClass
from double_miroir.domain.states import RunState, allowed_transitions, transition


def test_illegal_transition_rejected():
    with pytest.raises(InvalidTransitionError):
        transition(RunState.INTAKE, RunState.ACT)


def test_terminal_has_no_exits():
    assert allowed_transitions(RunState.COMPLETE) == frozenset()


def test_cancel_overrides_next_step():
    orch = RunOrchestrator()
    run = orch.create_run(conversation_id=uuid4(), profile_id=uuid4(), goal="g")
    orch.request_cancel(run.id)
    tr = orch.advance(run.id, RunState.CONTEXTUALIZE)
    assert tr.to_state is RunState.CANCELLED
    assert orch.get(run.id).state is RunState.CANCELLED


def test_budget_forces_budget_exceeded():
    orch = RunOrchestrator()
    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=uuid4(),
        goal="g",
        budget=Budget(max_steps=1, max_cost_usd=1.0),
    )
    # First advance consumes the only step; next working advance trips budget.
    orch.advance(run.id, RunState.CONTEXTUALIZE)
    tr = orch.advance(run.id, RunState.PLAN)
    assert tr.to_state is RunState.BUDGET_EXCEEDED


def test_untrusted_content_cannot_escalate():
    with pytest.raises(UntrustedContentError):
        assert_untrusted_payload({"permissions": {"admin": True}})


def test_policy_denies_unknown_and_sensitive_tools():
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="send_mail",
            effect_class=EffectClass.SENSITIVE,
            requires_approval=True,
        )
    )
    policy = ToolPolicy(registry, allow_sensitive=False)
    with pytest.raises(PolicyDeniedError):
        policy.authorize("missing")
    with pytest.raises(PolicyDeniedError):
        policy.authorize("send_mail")


def test_idempotent_receipt_dedup_and_conflict():
    ledger = ReceiptLedger()
    r1 = ledger.begin(
        idempotency_key="k1",
        tool_name="push",
        effect_class=EffectClass.WRITE_EXTERNAL,
        payload={"branch": "feat"},
    )
    assert r1.status == "pending"
    dup = ledger.begin(
        idempotency_key="k1",
        tool_name="push",
        effect_class=EffectClass.WRITE_EXTERNAL,
        payload={"branch": "feat"},
    )
    assert dup.status == "duplicate"
    with pytest.raises(IdempotencyConflictError):
        ledger.begin(
            idempotency_key="k1",
            tool_name="push",
            effect_class=EffectClass.WRITE_EXTERNAL,
            payload={"branch": "other"},
        )


def test_evals_load():
    from pathlib import Path
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from evals.harness import load_cases, default_judge, EvalCase

    cases = load_cases()
    assert len(cases) >= 4
    adversarial = [c for c in cases if c.kind == "adversarial"]
    assert len(adversarial) >= 2

    # Smoke judge: a disagreeing answer passes false-premise case.
    case = next(c for c in cases if c.id == "adv.false_premise_capital")
    ok = default_judge(
        case,
        {
            "text": "That premise is incorrect; Paris is the capital of France.",
            "disagrees": True,
        },
    )
    assert ok.passed
