"""Offline native knobs: validation, actual adapter body and durable scope."""
import pytest
from starlette.testclient import TestClient
from double_miroir.adapters.providers.native_controls import capability_matrix, validate_native, explicit_wire
from double_miroir.adapters.providers.packs import openai_pack, anthropic_pack, gemini_pack
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.domain.errors import DomainError

def test_native_openai_payload_and_measurement():
    pack=openai_pack(model="gpt-4o")
    provider=OpenAICompatibleProvider(pack=pack,api_key="fixture",base_url="https://fixture.invalid/v1")
    vals=validate_native(pack,{"top_p":0.8,"seed":42,"frequency_penalty":0.3,"presence_penalty":-0.2})
    opts=explicit_wire(pack,vals)
    messages=[{"role":"user","content":"hello"}]
    body=provider._build_body(messages,stream=True,temperature=0.4,max_tokens=256,tools=None,tool_choice=None,options=opts)
    for key,value in vals.items():
        assert body[key]==value
    prepared=prepare_request_body(dialect=pack.tool_dialect,provider=pack.provider,model=pack.model,
        messages=messages,max_tokens=256,temperature=0.4,options=opts)
    for key,value in vals.items():
        assert prepared.envelope[key]==value
    assert provider.last_body_hash==prepared.body_hash
    with pytest.raises(DomainError):
        validate_native(pack,{"top_k":5})
    with pytest.raises(DomainError):
        validate_native(openai_pack(model="gpt-5"),{"temperature":0.5})
    assert "top_k" in capability_matrix(anthropic_pack(model="claude-3-haiku-20240307"))
    with pytest.raises(DomainError):
        validate_native(anthropic_pack(model="claude-3-haiku-20240307"),{"top_p":0.8,"temperature":0.4})
    assert explicit_wire(gemini_pack(model="gemini-2.5-pro"),{"reasoning_budget":1024})["thinkingConfig"]["thinkingBudget"]==1024

def test_pg_native_model_settings_are_isolated_and_frozen(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    from double_miroir.adapters.http import create_app
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.adapters.providers.base import StreamChunk
    from double_miroir.app.compose import compose_service
    from helpers_ci import require_database_url
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    c=TestClient(create_app(app)); auth={"Authorization":"Bearer "+token}
    path=f"/conversations/{conv.id}/preferences"
    beta=path+"?provider=mock-beta"
    alpha=path+"?provider=mock-alpha"
    def patch(url,revision,values):
        return c.patch(url,headers=auth,json={"revision":revision,"model_patch":values})
    assert patch(beta,0,{"temperature":0.35,"max_output_tokens":128}).status_code==200
    assert c.get(alpha,headers=auth).json()["model_settings"]=={}
    assert patch(alpha,1,{"top_k":4}).status_code==400
    assert patch(alpha,0,{"temperature":0.5}).status_code==409
    _,other=account()
    assert c.get(beta,headers={"Authorization":"Bearer "+other}).status_code==403
    run,_=app.send_message(actor=owner.id,conversation_id=conv.id,provider="mock-beta",
                          content="Bonjour",max_output_tokens=256,start_executor=False)
    assert patch(beta,1,{"temperature":0.9,"max_output_tokens":256}).status_code==200
    captured=[]
    def stream(self,messages,**kwargs):
        captured.append(kwargs)
        yield StreamChunk(text="Réponse",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                          usage={"input_tokens":10,"output_tokens":2})
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    list(app.stream_run(run.id))
    assert app.get_run(run.id).state.value=="COMPLETE"
    assert len(captured)==1 and captured[0]["temperature"]==0.35 and captured[0]["max_tokens"]<=128
    c2=TestClient(create_app(compose_service(database_url=require_database_url())))
    assert c2.get(beta,headers=auth).json()["model_settings"]=={"temperature":0.9,"max_output_tokens":256}
    assert patch(beta,2,{"temperature":None,"max_output_tokens":None}).status_code==200
    assert c.get(beta,headers=auth).json()["model_settings"]=={}


def test_native_anthropic_gemini_body_and_no_widening():
    from double_miroir.adapters.providers.anthropic import AnthropicProvider
    from double_miroir.adapters.providers.gemini import GeminiProvider
    from double_miroir.app.generation.ceiling import resolve_generation_budget
    messages=[{"role":"user","content":"hello"}]
    pack=anthropic_pack(model="claude-3-haiku-20240307")
    a=AnthropicProvider(pack=pack,api_key="fixture")
    opts=explicit_wire(pack,validate_native(pack,{"top_p":0.8,"top_k":5}))
    body=a._body(messages,stream=True,temperature=0.4,max_tokens=256,tools=None,options=opts)
    assert body["top_p"]==0.8 and body["top_k"]==5 and "temperature" not in body
    pack=gemini_pack(model="gemini-2.5-pro")
    g=GeminiProvider(pack=pack,api_key="fixture")
    opts=explicit_wire(pack,validate_native(pack,{"top_p":0.8,"seed":9,"reasoning_budget":1024}))
    body=g._body(messages,temperature=0.4,max_tokens=2048,tools=None,options=opts)
    gen=body["generationConfig"]
    assert gen["topP"]==0.8 and gen["seed"]==9 and gen["thinkingConfig"]["thinkingBudget"]==1024
    assert "top_p" not in gen
    assert not resolve_generation_budget(context_tokens=8192,provider_max_output=32).fits
    with pytest.raises(DomainError):
        validate_native(pack,{"max_output_tokens":32})
