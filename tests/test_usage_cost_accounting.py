"""Missing usage is not free; OpenRouter cost is only trusted on its known wire."""
import json
import httpx
import pytest
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_compatible_pack
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.usage.normalize import normalize_usage
from double_miroir.app.telemetry.call_port import CallPort
from double_miroir.domain.states import RunState

def adapter(host,usage):
    seen=[]
    def handler(req):
        seen.append(json.loads(req.content))
        frames=[{"choices":[{"delta":{"content":"Bonjour"}}]},
                {"choices":[{"delta":{},"finish_reason":"stop"}]}]
        if usage is not None:frames.append({"choices":[],"usage":usage})
        return httpx.Response(200,content="".join("data: "+json.dumps(f)+"\n\n" for f in frames)+"data: [DONE]\n\n")
    return OpenAICompatibleProvider(pack=openai_compatible_pack(model="test-model"),
        base_url=host,api_key="fixture",client=httpx.Client(transport=httpx.MockTransport(handler))),seen

@pytest.mark.parametrize("reported",[0,0.003354,0.003922])
def test_openrouter_cost_even_zero_and_usage_only_frame(reported):
    provider,seen=adapter("https://openrouter.ai/api/v1",{"prompt_tokens":1752,"completion_tokens":12,"cost":reported})
    port=CallPort()
    chunks=list(port.stream(provider,[{"role":"user","content":"Bonjour"}],max_tokens=128))
    assert seen[0]["usage"]=={"include":True}
    record=chunks[-1][1]
    assert record.input_tokens==1752 and record.output_tokens==12
    assert record.cost_usd==reported and record.cost_source=="provider_reported"
    assert record.provider_reported_cost_usd==reported

def test_other_compatible_endpoint_does_not_assume_cost_semantics():
    provider,seen=adapter("https://example.test/v1",{"prompt_tokens":100,"completion_tokens":10,"cost":0})
    rec=list(CallPort().stream(provider,[{"role":"user","content":"x"}],max_tokens=128))[-1][1]
    assert "usage" not in seen[0] and "stream_options" not in seen[0]
    assert rec.cost_source=="tariff_estimate" and rec.cost_usd==pytest.approx(.00022)

def test_partial_or_missing_counters_unknown_and_summary_not_zero():
    assert normalize_usage({"prompt_tokens":100},provider="openai-compatible",cost_per_1k=.002).cost_usd is None
    provider,_=adapter("https://example.test/v1",None)
    port=CallPort()
    rec=list(port.stream(provider,[{"role":"user","content":"x"}],max_tokens=128))[-1][1]
    assert rec.cost_usd is None and rec.quality=="unknown"
    assert port.summary()["cost_usd_total"] is None

@pytest.mark.parametrize("usage",[None,{"prompt_tokens":100,"completion_tokens":10,"cost":0},{"prompt_tokens":100,"completion_tokens":10,"cost":.003354}])
def test_direct_chat_actual_reservation_and_settlement(usage):
    provider,seen=adapter("https://openrouter.ai/api/v1",usage)
    gateway=ProviderGateway(register_http=False)
    gateway.register(provider)
    svc=ConversationService(gateway=gateway,inference=ChatInferenceConfig(
        enable_intake_aux=False,enable_rewrite=False,enable_compaction=False,
        enable_async_memory=False,enable_async_postprocess=False,local_title=True))
    profile,_=svc.bootstrap_profile(email="usage-repair@example.test",display_name="Test")
    conv=svc.create_conversation(profile_id=profile.id)
    run,_=svc.send_message(conversation_id=conv.id,actor=profile.id,content="Bonjour",provider="openai-compatible",start_executor=False)
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE
    events=svc.events_since(run.id)
    reserve=next(e for e in events if e.event_type=="run.main_reserved")
    receipt=next(e for e in events if e.event_type=="run.call_record" and e.payload["phase"]=="main")
    assert reserve.seq<receipt.seq and receipt.payload["reservation_id"]==reserve.payload["reservation_id"]
    assert len(seen)==1
    assert receipt.payload["reserved_cost_usd"]>0
    if usage is None:
        assert receipt.payload["cost_usd"] is None
        assert receipt.payload["budget_charge_usd"]==receipt.payload["reserved_cost_usd"]
    else:
        assert receipt.payload["cost_usd"]==usage["cost"]
        assert receipt.payload["budget_charge_usd"]==usage["cost"]
    assert svc.get_run(run.id).budget.cost_usd_used==pytest.approx(receipt.payload["budget_charge_usd"])


def test_generic_endpoint_explicit_usage_opt_in(monkeypatch):
    monkeypatch.setenv("DM_OPENAI_COMPAT_USAGE_ENDPOINTS","https://example.test/v1/")
    provider,seen=adapter("https://example.test/v1",{"prompt_tokens":12,"completion_tokens":2})
    rec=list(CallPort().stream(provider,[{"role":"user","content":"x"}],max_tokens=128))[-1][1]
    assert seen[0]["stream_options"]=={"include_usage":True}
    assert rec.cost_source=="tariff_estimate"
    other,seen_other=adapter("https://other.example.test/v1",None)
    list(CallPort().stream(other,[{"role":"user","content":"x"}],max_tokens=128))
    assert "stream_options" not in seen_other[0]

def test_real_zero_token_placeholder_is_not_free():
    nu=normalize_usage({"prompt_tokens":0,"completion_tokens":0,"total_tokens":0},provider="openai-compatible",cost_per_1k=.002)
    assert nu.cost_usd is None

def test_direct_chat_refuses_unaffordable_request_before_transport():
    from double_miroir.domain.entities import Budget
    provider,seen=adapter("https://example.test/v1",None)
    gateway=ProviderGateway(register_http=False)
    gateway.register(provider)
    svc=ConversationService(gateway=gateway,inference=ChatInferenceConfig(
        enable_intake_aux=False,enable_rewrite=False,enable_compaction=False,
        enable_async_memory=False,enable_async_postprocess=False,local_title=True))
    profile,_=svc.bootstrap_profile(email="budget-repair@example.test",display_name="Test")
    conv=svc.create_conversation(profile_id=profile.id)
    run,_=svc.send_message(conversation_id=conv.id,actor=profile.id,content="Bonjour",provider="openai-compatible",
        budget=Budget(max_cost_usd=.000000001),start_executor=False)
    list(svc.stream_run(run.id))
    assert not seen
    assert svc.get_run(run.id).state is RunState.BUDGET_EXCEEDED
