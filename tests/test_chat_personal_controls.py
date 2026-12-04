"""Personal preferences, actual inference accounting and multi-chat topology."""
from decimal import Decimal
from uuid import uuid4

import pytest
from starlette.testclient import TestClient
from double_miroir.adapters.http import create_app
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.conversation.multi_chat import provider_family, MultiChatConfig
from double_miroir.app.usage.normalize import normalize_usage
from double_miroir.adapters.providers.base import StreamChunk


def test_surface_and_zero_usage():
    c=TestClient(create_app(ConversationService()))
    page=c.get("/").text
    for marker in ('id="chat-advanced"','id="thread-system-prompt"','id="profile-biography"',
                   'id="chat-usage-price"','/assets/personal-controls.js'):
        assert marker in page
    assert c.get("/assets/personal-controls.js").status_code==200
    n=normalize_usage({"prompt_tokens":0,"completion_tokens":0,
        "prompt_tokens_details":{"cached_tokens":0},"cache_creation_input_tokens":0})
    assert (n.input_tokens,n.output_tokens,n.cache_read_tokens,n.cache_write_tokens)==(0,0,0,0)
    assert provider_family("openai-compatible:custom")=="openai-compatible"
    assert provider_family("anthropic")=="anthropic"


def test_pg_settings_frozen_and_counted(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.app.compose import compose_service
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    c=TestClient(create_app(app));auth={"Authorization":"Bearer "+token}
    profile="/settings/chat-preferences"; thread=f"/conversations/{conv.id}/preferences"
    def patch(path,rev,values):
        return c.patch(path,headers=auth,json={"revision":rev,"patch":values})
    assert patch(profile,0,{"biography":"BIO_UNIQUE_42","usd_to_eur":0.9,"fx_date":"2026-12-04"}).status_code==200
    assert patch(thread,0,{"system_prompt":"SYSTEM_UNIQUE_42","temperature":0.35,
                          "max_context_tokens":8192,"max_prompt_tokens":6000}).status_code==200
    assert patch(thread,0,{"temperature":0.4}).status_code==409
    _,other=account()
    assert c.get(thread,headers={"Authorization":"Bearer "+other}).status_code==403
    captured=[]
    def stream(self,messages,**kwargs):
        captured.append((messages,kwargs))
        yield StreamChunk(text="Réponse",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
            usage={"input_tokens":1000,"output_tokens":200,"cache_read_input_tokens":100,
                   "cache_creation_input_tokens":0})
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    run,_=app.send_message(actor=owner.id,conversation_id=conv.id,provider="mock-beta",
                          content="Bonjour",max_output_tokens=256,start_executor=False)
    assert patch(thread,1,{"system_prompt":"SYSTEM_NEW_43","temperature":0.9}).status_code==200
    list(app.stream_run(run.id))
    assert app.get_run(run.id).state.value=="COMPLETE"
    assert len(captured)==1
    messages,kwargs=captured[0]
    assert kwargs["temperature"]==0.35
    assert "SYSTEM_UNIQUE_42" in str(messages) and "SYSTEM_NEW_43" not in str(messages)
    assert "BIO_UNIQUE_42" in str(messages)
    assert "PLATFORM POLICY" in str(messages)
    usage=f"/conversations/{conv.id}/usage"
    row=c.get(usage,headers=auth).json()
    assert row["input_tokens"]==1000 and row["output_tokens"]==200
    assert row["cache_read_tokens"]==100 and row["cache_write_tokens"]==0
    assert row["calls"]==1 and row["legacy_runs"]==0
    assert Decimal(row["cost_eur"])==(Decimal(str(row["cost_usd"]))*Decimal("0.9")).quantize(Decimal("0.0001"))
    # Recomposition reads SQL, not the previous service's CallPort memory.
    from helpers_ci import require_database_url
    app2=compose_service(database_url=require_database_url())
    c2=TestClient(create_app(app2))
    assert c2.get(thread,headers=auth).json()["system_prompt"]=="SYSTEM_NEW_43"
    assert c2.get(usage,headers=auth).json()["input_tokens"]==1000
    assert patch(thread,2,{"max_prompt_tokens":128}).status_code==200
    blocked,_=app.send_message(actor=owner.id,conversation_id=conv.id,provider="mock-beta",
                           content="Bonjour "*200,max_output_tokens=256,start_executor=False)
    list(app.stream_run(blocked.id))
    assert app.get_run(blocked.id).state.value!="COMPLETE" and len(captured)==1
    isolated=app.create_project(owner_profile_id=owner.id,name="isolated biography",memory_policy="project")
    isolated_conv=app.create_conversation(profile_id=owner.id,project_id=isolated.id)
    run2,_=app.send_message(actor=owner.id,conversation_id=isolated_conv.id,provider="mock-beta",content="Bonjour",start_executor=False)
    list(app.stream_run(run2.id))
    assert len(captured)==2 and "BIO_UNIQUE_42" not in str(captured[1][0])


def test_pg_multi_configuration_and_participation(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    c=TestClient(create_app(app));auth={"Authorization":"Bearer "+token}
    a,b=str(uuid4()),str(uuid4())
    spec={"participants":[
        {"id":a,"name":"Alpha","color":"#315d86","provider":"mock-alpha","model":"alpha-echo"},
        {"id":b,"name":"Beta","color":"#80512f","provider":"mock-beta","model":"beta-mirror"}],
        "order":[a,b,a,b,a,b,a],"memory":"provider"}
    # Resolve the fixture model from actual pack, not a guessed external identifier.
    spec["participants"][0]["model"]=app.gateway.get("mock-alpha").pack.model
    path=f"/conversations/{conv.id}/multi-chat"
    assert c.get(path,headers=auth).json()["config"] is None
    bad={**spec,"order":[a]*8}
    assert c.patch(path,headers=auth,json={"revision":0,"config":bad}).status_code==400
    result=c.patch(path,headers=auth,json={"revision":0,"config":spec})
    assert result.status_code==200,result.text
    assert result.json()["execution_available"] is True
    assert set(result.json()["execution_modes"])=={"shared","provider","biography","fresh"}
    assert result.json()["config"]["order"]==spec["order"]
    assert c.patch(path,headers=auth,json={"revision":0,"config":spec}).status_code==409
    _,other=account()
    assert c.get(path,headers={"Authorization":"Bearer "+other}).status_code==403
    def rows():
        return app.chat_store.pg.fetchall("SELECT provider_family FROM conversation_provider_participation WHERE conversation_id=%s",(str(conv.id),))
    assert rows()==[]
    run,_=app.send_message(actor=owner.id,conversation_id=conv.id,provider="mock-beta",
                          content="Bonjour",start_executor=False)
    list(app.stream_run(run.id))
    assert [r[0] for r in rows()]==["mock-beta"]
