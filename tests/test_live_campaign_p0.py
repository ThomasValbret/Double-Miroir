"""Regression witnesses grounded in the Dec 11 live campaign (no paid calls)."""
import json

import httpx
import pytest

from double_miroir.adapters.providers.packs import openai_pack
from double_miroir.adapters.providers.native_controls import validate_native
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.ollama_cloud import cloud_pack, BASE_URL
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.app.usage.normalize import normalize_usage
from double_miroir.app.telemetry.call_port import CallPort
from double_miroir.app.conversation.system_prompt import build_system_skeleton
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.effort import resolve_effort
from double_miroir.domain.errors import DomainError


def test_luna_measured_and_sent_tool_effort_are_identical():
    pack = openai_pack(model="gpt-6-luna")
    assert pack.capabilities.max_tokens_field == "max_completion_tokens"
    assert not pack.capabilities.supports_temperature
    assert validate_native(pack, {"reasoning_effort":"none"}) == {"reasoning_effort":"none"}
    assert "reasoning_effort" in resolve_effort("auto", provider="openai", model=pack.model).wire
    with pytest.raises(DomainError):
        validate_native(openai_pack(model="gpt-5"), {"reasoning_effort":"none"})
    provider = OpenAICompatibleProvider(pack=pack,base_url="https://api.openai.com/v1",api_key="fixture")
    messages=[{"role":"user","content":"Check this"}]
    tools=[{"type":"function","function":{"name":"check","parameters":{"type":"object"}}}]
    for offered,expected in [(None,"high"),(tools,"none")]:
        opts={"reasoning_effort":"high"}
        sent=provider._build_body(messages,stream=True,temperature=0,max_tokens=1024,
                                  tools=offered,tool_choice="auto" if offered else None,options=opts)
        measured=prepare_request_body(dialect=pack.tool_dialect,provider=pack.provider,model=pack.model,
            messages=messages,max_tokens=1024,temperature=0,tools=offered,
            tool_choice="auto" if offered else None,options=opts)
        assert sent["reasoning_effort"] == measured.envelope["reasoning_effort"] == expected
        assert sent["max_completion_tokens"] == measured.envelope["max_completion_tokens"] == 1024
        assert "max_tokens" not in sent and "temperature" not in sent
        assert provider.last_body_hash == measured.body_hash
        assert opts == {"reasoning_effort":"high"}
    # Other model families are not subjected to Luna's tool restriction.
    other=openai_pack(model="gpt-5")
    adapter=OpenAICompatibleProvider(pack=other,base_url="https://api.openai.com/v1",api_key="fixture")
    sent=adapter._build_body(messages,stream=True,temperature=0,max_tokens=1024,
        tools=tools,tool_choice="auto",options={"reasoning_effort":"high"})
    assert sent["reasoning_effort"]=="high"


@pytest.mark.parametrize("model,expected,rate",[
    ("gpt-4o",.0035,.01),
    ("gpt-4o-mini",.00021,.0006),
    ("gpt-5.4-nano",.000325,.00125),
    ("gpt-6-luna",.000075,.00025),
])
def test_model_specific_openai_rates(model,expected,rate):
    pack=openai_pack(model=model)
    assert pack.cost_per_1k_tokens_usd==pytest.approx(rate)
    usage=normalize_usage({"prompt_tokens":1000,"completion_tokens":100,
                           "completion_tokens_details":{"reasoning_tokens":50}},
                         provider="openai",model=model,cost_per_1k=pack.cost_per_1k_tokens_usd)
    assert usage.billable_output_tokens()==100
    assert usage.cost_usd==pytest.approx(expected)
    assert usage.cost_source=="tariff_estimate"
    assert normalize_usage({"total_tokens":1100},provider="openai",model=model).cost_usd is None


def test_unknown_openai_tariff_and_inconsistent_counters_are_not_fabricated():
    assert normalize_usage({"prompt_tokens":100,"completion_tokens":10},provider="openai",
        model="unknown-model",cost_per_1k=.005).cost_usd is None
    assert normalize_usage({"prompt_tokens":100,"completion_tokens":10,"total_tokens":1000},
        provider="openai",model="gpt-4o").cost_usd is None
    assert normalize_usage({"prompt_tokens":0,"completion_tokens":0},provider="openai",
        model="gpt-4o").cost_usd is None
    assert normalize_usage({"prompt_tokens":10,"completion_tokens":3,"reasoning_tokens":0},
        provider="openai",model="gpt-4o").reflection_tokens==0


@pytest.mark.parametrize("present",[True,False])
def test_cloud_stream_usage_requested_and_missing_remains_unknown(present):
    seen=[]
    def handler(req):
        seen.append(json.loads(req.content))
        frames=[{"choices":[{"delta":{"content":"ok"}}]},
                {"choices":[{"delta":{},"finish_reason":"stop"}]}]
        if present:
            frames.append({"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":100,
                                                "completion_tokens_details":{"reasoning_tokens":50}}})
        return httpx.Response(200,content="".join("data: "+json.dumps(f)+"\n\n" for f in frames)+"data: [DONE]\n\n")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        p=OpenAICompatibleProvider(pack=cloud_pack("gemma4:31b"),base_url=BASE_URL,api_key="fixture",client=client)
        rec=list(CallPort().stream(p,[{"role":"user","content":"hi"}],max_tokens=128))[-1][1]
    assert seen[0]["stream_options"]=={"include_usage":True}
    assert rec.input_tokens==(1000 if present else None)
    if present:
        assert rec.output_tokens==100 and rec.reflection_tokens==50
        assert rec.cost_usd==pytest.approx(.00018)
    else:
        assert rec.cost_usd is None and rec.quality=="unknown"


def test_output_format_contract_no_longer_mandates_markdown():
    skeleton=build_system_skeleton(ChatInferenceConfig(),announced_tools=[])
    assert "[FORMAT] Markdown." not in skeleton
    assert "JSON brut" in skeleton and "valeur seule" in skeleton
    assert "ne rajoute ni Markdown" in skeleton
    assert "Markdown answers" not in openai_pack(model="gpt-4o").prompt_adaptation
    assert "explicitly requested output format" in openai_pack(model="gpt-4o").prompt_adaptation


def test_rebinding_model_refreshes_native_pack_and_tariff():
    from double_miroir.adapters.providers.model_bind import bind_provider_model
    adapter=OpenAICompatibleProvider(pack=openai_pack(model="gpt-4o"),
        base_url="https://api.openai.com/v1",api_key="fixture")
    switched=bind_provider_model(adapter,"gpt-6-luna")
    assert switched.pack.model=="gpt-6-luna"
    assert switched.pack.capabilities.max_tokens_field=="max_completion_tokens"
    assert switched.pack.cost_per_1k_tokens_usd==pytest.approx(.00025)
    assert switched.base_url==adapter.base_url and switched.api_key==adapter.api_key
    cloud=OpenAICompatibleProvider(pack=cloud_pack("gemma4:31b"),base_url=BASE_URL,api_key="fixture")
    assert bind_provider_model(cloud,"gpt-oss:120b").pack.cost_per_1k_tokens_usd==pytest.approx(.0006)
    assert not bind_provider_model(cloud,"unknown-cloud-model").pack.available


def test_luna_auxiliary_measurement_omits_temperature_without_explicit_effort():
    pack=openai_pack(model="gpt-6-luna")
    provider=OpenAICompatibleProvider(pack=pack,base_url="https://api.openai.com/v1",api_key="fixture")
    messages=[{"role":"user","content":"Check this"}]
    body=provider._build_body(messages,stream=False,temperature=0,max_tokens=512,
                              tools=None,tool_choice=None,options=None)
    measured=prepare_request_body(dialect=pack.tool_dialect,provider=pack.provider,model=pack.model,
        messages=messages,max_tokens=512,temperature=0,stream=False)
    assert "temperature" not in measured.envelope and "temperature" not in body
    assert provider.last_body_hash==measured.body_hash
