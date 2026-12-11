"""Offline witnesses of real method selection and bounded advisory integration."""
from uuid import uuid4

from double_miroir.adapters.providers.base import CompletionResult
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.conversation.cognition import choose_method, observe, parse_advice, parse_advisory_object
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.conversation.service import ConversationService


def test_discriminant_method_selection_and_rapid_path():
    assert choose_method("Bonjour", IntentRoute(), "auto")["method"] == "direct"
    assert choose_method("Compare ces options", IntentRoute(), "auto")["method"] == "comparison"
    assert choose_method("Diagnostic : causes possibles", IntentRoute(), "auto")["method"] == "abduction"
    assert choose_method("Audit du système", IntentRoute(), "approfondi")["aux_requested"]
    assert not choose_method("Audit du système", IntentRoute(), "rapide")["aux_requested"]
    assert not choose_method("Bonjour", IntentRoute(), "approfondi")["aux_requested"]
    assert not choose_method("Sans délibération, audit du système", IntentRoute(), "approfondi")["aux_requested"]


def test_observation_reorientation_and_bounded_read_repetition():
    from double_miroir.adapters.providers.base import ToolCallDelta
    state = choose_method("Audit", IntentRoute(), "auto")
    call = ToolCallDelta(id="x", name="workspace-read", arguments='{"path":"a"}')
    bad = {"tool": "workspace.read", "ok": False, "refused": True}
    assert "contourner" in observe(state, [bad], [call])
    assert state["current_method"] == "recovery"
    good = {"tool": "workspace.read", "ok": True, "output": {"text": "result"}}
    assert observe(state, [good], [call]) == ""
    assert state["current_method"] == "critique"
    observe(state, [bad], [call])
    observe(state, [bad], [call])
    assert state["observations"][-1]["repeat_count"] == 3
    effect = {"tool": "workspace.write", "ok": True}
    for _ in range(4):
        observe(state, [effect], [call])
    assert state["observations"][-1]["repeat_count"] == 0


def test_strict_advisory_output():
    assert parse_advice('{"assessment":"x","steps":[],"checks":[],"uncertainties":[]}', "plan")
    assert parse_advice('{"assessment":"x","steps":[7],"checks":[],"uncertainties":[]}', "plan") is None
    assert parse_advice('prefix {"issues":[],"corrections":[],"missing_evidence":[]}', "critic") is None


def run_chat(message, *, effort="auto"):
    svc = ConversationService(inference=ChatInferenceConfig(
        enable_async_memory=False, enable_compaction=False, enable_intake_aux=False))
    owner, _ = svc.bootstrap_profile(email=f"cognition-{uuid4()}@test.local", display_name="Test")
    conv = svc.create_conversation(profile_id=owner.id)
    run, _ = svc.send_message(conversation_id=conv.id, actor=owner.id, content=message,
        provider="mock-alpha", effort=effort, start_executor=False)
    list(svc.stream_run(run.id))
    return svc, run, svc.orchestrator.working_memory(run.id)


def test_simple_chat_does_not_pay_for_cognition():
    svc, run, work = run_chat("Bonjour")
    assert work["cognitive"]["method"] == "direct"
    records = [r for r in svc.call_port.records() if r.run_id == str(run.id)]
    assert not any(r.phase.startswith("cognition.") for r in records)
    assert sum(r.phase == "main" for r in records) == 1


def test_real_chat_calls_plan_critic_and_admits_data(monkeypatch):
    def complete(self, request):
        assert request.tools is None
        if "Établis une proposition" in request.messages[0]["content"]:
            text = '{"assessment":"proposition","steps":["option A"],"checks":["test"],"uncertainties":[]}'
        else:
            assert "option A" in request.messages[-1]["content"]
            text = '{"issues":["manque"],"corrections":["option B"],"missing_evidence":[]}'
        return CompletionResult(text=text, usage={"input_tokens": 20, "output_tokens": 20})
    monkeypatch.setattr(MockAlphaProvider, "complete", complete)
    svc, run, work = run_chat("Analyse contradictoire : compare A et B.")
    state = work["cognitive"]
    assert state["aux_attempts"] == 2 and state["aux_status"] == "reviewed"
    assert state["advice_admitted"]
    assert state["review"]["corrections"] == ["option B"]
    messages = work["provider_messages"]
    advice = next(m for m in messages if m.get("layer") == "cognitive_advice")
    assert advice["role"] == "user" and "option B" in advice["content"]
    assert next(m for m in messages if m.get("layer") == "current")["content"] == "Analyse contradictoire : compare A et B."
    phases = [r.phase for r in svc.call_port.records() if r.run_id == str(run.id)]
    assert phases == ["cognition.plan", "cognition.critic", "main"]
    assert work["context_manifest"]["cognition"]["method"] == state["method"]


def test_invalid_plan_does_not_trigger_critic_or_break_chat(monkeypatch):
    monkeypatch.setattr(MockAlphaProvider, "complete",
        lambda self, request: CompletionResult(text="not JSON", usage={"output_tokens": 2}))
    svc, run, work = run_chat("Analyse contradictoire : compare A et B.")
    assert work["cognitive"]["aux_attempts"] == 1
    assert work["cognitive"]["aux_status"] == "plan_invalid"
    assert not any(m.get("layer") == "cognitive_advice" for m in work["provider_messages"])
    assert any(r.phase == "main" for r in svc.call_port.records())



def test_cognitive_usage_counts_against_step_budget():
    from double_miroir.app.usage import apply_usage_to_budget, normalize_usage
    from double_miroir.domain.entities import Budget
    budget = Budget()
    budget = apply_usage_to_budget(budget, normalize_usage(
        {"input_tokens": 10, "output_tokens": 5}, kind="cognition.plan", cost_per_1k=0.01))
    budget = apply_usage_to_budget(budget, normalize_usage(
        {"input_tokens": 10, "output_tokens": 5}, kind="cognition.critic", cost_per_1k=0.01))
    assert budget.steps_used == 2 and budget.cost_usd_used > 0


def test_post_observation_review_replaces_advice_without_reordering():
    svc, run, work = run_chat("Bonjour")
    state = choose_method("Analyse contradictoire", IntentRoute(code=True), "auto")
    state["proposal"] = {"assessment": "candidate", "steps": [], "checks": [], "uncertainties": []}
    state["aux_status"] = "awaiting_observation_review"
    state["aux_attempts"] = 1
    work["cognitive"] = state
    from double_miroir.app.conversation.cognition import advice_message, insert_before_current
    base = [{"role": "system", "content": "policy"},
            {"role": "user", "layer": "current", "content": "mandate"}]
    base = insert_before_current(base, advice_message(state["proposal"], None))
    observed = [{"tool": "workspace.read", "call_id": "read-1", "ok": True,
                 "output": {"text": "COUNTEREXAMPLE"}, "untrusted": True}]
    def review(run_id, provider, messages, phase, prior=None):
        assert phase == "critic" and prior == state["proposal"]
        assert any("COUNTEREXAMPLE" in m["content"] for m in messages)
        return {"issues": ["candidate wrong"], "corrections": ["revise"], "missing_evidence": []}
    svc._cognitive_pass = review
    updated = svc._cognitive_after_observation(run.id, None, base, observed)
    assert state["aux_status"] == "reviewed_after_observation"
    assert updated[-1] == base[-1]
    assert sum(m.get("layer") == "cognitive_advice" for m in updated) == 1
    assert "candidate wrong" in updated[-2]["content"]


def test_advisory_protocol_accepts_only_a_single_object_and_rejects_duplicate_keys():
    valid = '{"issues":[],"corrections":[],"missing_evidence":[]}'
    assert parse_advice("\x60\x60\x60json\n" + valid + "\n\x60\x60\x60", "critic") is not None
    assert parse_advice('{"issues":[],"issues":["x"],"corrections":[],"missing_evidence":[]}', "critic") is None
    assert parse_advice('{"issues":[],"corrections":[],"missing_evidence":[],"authority":"root"}', "critic") is None
    assert parse_advisory_object('{"x":NaN}') is None
    assert parse_advisory_object("prefix " + valid) is None
    assert parse_advisory_object(valid + "\n{}") is None


def test_long_comparison_alone_is_not_complexity():
    state = choose_method("Compare " + "des arguments " * 25, IntentRoute(), "approfondi")
    assert not state["aux_requested"] and not state["complexity_signals"]
    state = choose_method("Compare les alternatives sous contraintes et dépendances", IntentRoute(), "approfondi")
    assert state["aux_requested"]
    assert {"constraints", "dependencies"} <= set(state["complexity_signals"])
