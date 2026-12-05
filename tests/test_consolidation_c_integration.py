"""Integration witnesses: real tool stack, no network or paid provider."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from double_miroir.adapters.providers.base import CompletionRequest, CompletionResult, StreamChunk
from double_miroir.app.telemetry.call_port import CallPort
from double_miroir.app.tools.builtin import build_read_tool_stack
from double_miroir.app.tools.registry import ToolDefinition
from double_miroir.app.usage.normalize import normalize_usage
from double_miroir.domain.errors import BudgetExceededError


class Provider:
    pack = SimpleNamespace(provider="mock-test", model="fixture", cost_per_1k_tokens_usd=0.0)

    def __init__(self):
        self.calls = 0

    def complete(self, request):
        self.calls += 1
        return CompletionResult(text="ok", usage={"input_tokens": 2, "output_tokens": 1})

    def stream(self, messages, **kwargs):
        self.calls += 1
        yield StreamChunk(text="partial", index=0)


def test_port_denial_precedes_provider_call():
    port, provider = CallPort(), Provider()
    def deny(*args):
        raise BudgetExceededError("auxiliary ceiling")
    port.before_aux = deny
    with pytest.raises(BudgetExceededError):
        port.complete(provider, CompletionRequest(messages=[]), phase="extract", run_id=uuid4())
    assert provider.calls == 0
    assert port.records() == []


def test_port_reservation_reaches_receipt():
    port, provider = CallPort(), Provider()
    port.before_aux = lambda *args: {"reservation_id": "reserved", "reserved_cost_usd": 0.1}
    sink = []
    port.record_sink = sink.append
    _, record = port.complete(provider, CompletionRequest(messages=[]), phase="extract", run_id=uuid4())
    assert provider.calls == 1
    assert record.reservation_id == "reserved"
    assert record.reserved_cost_usd == 0.1
    assert sink == [record]


@pytest.mark.parametrize("close_early", [False, True])
def test_incomplete_stream_has_exactly_one_failed_receipt(close_early):
    port, provider = CallPort(), Provider()
    stream = port.stream(provider, [], run_id=uuid4())
    if close_early:
        next(stream)
        stream.close()
    else:
        list(stream)
    assert provider.calls == 1
    assert len(port.records()) == 1
    assert not port.records()[0].ok
    assert port.records()[0].interrupted


def test_embedding_dimensions_are_not_tokens():
    port = CallPort()
    record = port.record_embedding(provider="remote", model="embedding", dims=768)
    assert record.embedding_dims == 768 and record.input_tokens is None
    assert record.cost_usd is None
    assert port.summary()["unknown_cost_calls"] == 1


def test_unknown_remote_cost_is_not_free():
    usage = normalize_usage({"input_tokens": 20, "output_tokens": 5}, provider="remote", cost_per_1k=0)
    assert usage.cost_usd is None


def test_missing_handler_refuses_and_invalid_input_does_not_dispatch():
    stack = build_read_tool_stack()
    stack.registry.register(ToolDefinition(name="unwired"))
    refusal = stack.invoker.invoke("unwired", {}, allowed_tools={"unwired"})
    assert refusal.output["reason"] == "handler_unavailable"
    seen = []
    stack.registry.register(ToolDefinition(name="strict", input_schema={
        "type": "object", "required": ["n"], "properties": {"n": {"type": "integer", "minimum": 1}}}),
        lambda data: seen.append(data) or {"ok": True})
    invalid = stack.invoker.invoke("strict", {"n": 0}, allowed_tools={"strict"})
    assert invalid.output["reason"] == "schema_invalid"
    assert seen == []


def test_read_output_contract_failure_is_not_success():
    stack = build_read_tool_stack()
    stack.registry.register(ToolDefinition(name="bad_output", output_schema={
        "type": "object", "required": ["answer"], "properties": {"answer": {"type": "integer"}}}),
        lambda _: {"ok": True, "answer": "wrong"})
    result = stack.invoker.invoke("bad_output", {}, allowed_tools={"bad_output"})
    assert not result.output["ok"]
    assert result.output["reason"] == "output_schema_invalid"


def test_offline_web_does_not_search_demo_corpus(monkeypatch):
    from double_miroir.app.research.web_public import PublicWebBackend
    monkeypatch.setenv("DM_RESEARCH_OFFLINE", "1")
    monkeypatch.setattr("double_miroir.app.research.web_public.get_public_backend",
                        lambda: PublicWebBackend(allow_network=False, stub_fallback=True))
    stack = build_read_tool_stack()
    result = stack.search.search("ReAct state machine")
    assert result["backend"] == "web_public"
    assert not result["ok"] and not result["hits"]
    fixture = stack.search.search("ReAct state machine", source="fixture")
    assert fixture["reason"] == "fixture_search_disabled"
    assert not stack.evidence.list_entries()


def test_explicit_fixture_is_labeled_and_not_citable():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    rid, profile = uuid4(), uuid4()
    result = stack.search.search("policy decides", source="fixture", run_id=rid, profile_id=profile)
    assert result["backend"] == "fixture_corpus"
    hit = result["hits"][0]
    assert hit["stub"]
    denied = stack.invoker.invoke("research.evidence",
        {"span_id": hit["span_id"], "profile_id": str(profile), "run_id": str(rid)},
        run_id=rid, allowed_tools={"research.evidence"})
    assert denied.output["refused"]
