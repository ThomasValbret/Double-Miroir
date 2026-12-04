"""Lot 21: real provider invocations, shared transcript, durable cycle cursor."""
import threading
import time
from uuid import UUID, uuid4

import pytest
from starlette.testclient import TestClient
from double_miroir.adapters.http import create_app
from double_miroir.adapters.providers.base import StreamChunk
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.domain.errors import DomainError


def wait_state(runtime,actor,thread,cycle,expected):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        row=runtime.view(actor,thread,cycle)
        if row["status"] in expected or row["status"] in {"FAILED","COMPLETE","STOPPED"}:
            return row
        time.sleep(.05)
    pytest.fail("cycle did not reach a boundary: "+str(row))


def test_pg_multi_cycle_real_order_pause_restart_and_intervention(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    from double_miroir.app.compose import compose_service
    from helpers_ci import require_database_url
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    c=TestClient(create_app(app));auth={"Authorization":"Bearer "+token}
    _,other=account()
    base=f"/conversations/{conv.id}/multi-chat"
    path=base+"/cycles"
    a,b=str(uuid4()),str(uuid4())
    order=[a,b,a,b,a,b,a]
    spec={"participants":[
        {"id":a,"name":"Alpha","color":"#315d86","provider":"mock-alpha","model":app.gateway.get("mock-alpha").pack.model,
         "max_output_tokens":256,"native_settings":{"temperature":0.2}},
        {"id":b,"name":"Beta","color":"#80512f","provider":"mock-beta","model":app.gateway.get("mock-beta").pack.model,
         "max_output_tokens":256,"native_settings":{"temperature":0.8}}],
         "order":order,"memory":"fresh"}
    assert c.patch(base,headers=auth,json={"revision":0,"config":spec}).json()["execution_available"] is True
    assert c.patch("/settings/chat-preferences",headers=auth,json={"revision":0,"patch":{"biography":"PRIVATE_BIO_SENTINEL"}}).status_code==200
    assert c.patch(f"/conversations/{conv.id}/preferences",headers=auth,json={"revision":0,"patch":{"system_prompt":"PRIVATE_THREAD_SENTINEL"}}).status_code==200
    entered=threading.Event(); release=threading.Event(); calls=[]
    def stream(self,messages,**kwargs):
        calls.append((self.pack.provider,messages,kwargs))
        if len(calls)==1:
            entered.set()
            assert release.wait(10)
        yield StreamChunk(text=f"ANSWER_{len(calls)}",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                         usage={"input_tokens":100,"output_tokens":10,"cached_tokens":0})
    monkeypatch.setattr(MockAlphaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    cycle=uuid4()
    body={"cycle_id":str(cycle),"content":"INITIAL_USER_ANCHOR","config_revision":1,
          "max_cost_usd":1.0,"consent_share_transcript":True}
    assert c.post(path,headers=auth,json={**body,"consent_share_transcript":False}).status_code==400
    assert c.post(path,headers={"Authorization":"Bearer "+other},json=body).status_code==403
    row=app.multi_runtime.start(owner.id,conv.id,body,launch=False)
    assert row["cursor"]==0 and calls==[]
    assert app.multi_runtime.start(owner.id,conv.id,body,launch=False)["id"]==str(cycle)
    assert c.post(path,headers=auth,json={**body,"cycle_id":str(uuid4())}).status_code==400
    assert c.post(f"/conversations/{conv.id}/messages",headers=auth,json={"content":"ordinary","provider":"mock-beta"}).status_code==400
    assert c.get(path,headers={"Authorization":"Bearer "+other}).status_code==403
    driver=threading.Thread(target=app.multi_runtime.drive,args=(owner.id,conv.id,cycle),daemon=True);driver.start()
    try:
        assert entered.wait(10)
        row=app.multi_runtime.view(owner.id,conv.id,cycle)
        assert row["steps"][0]["run_id"]
        app.multi_runtime.action(owner.id,conv.id,cycle,{"action":"pause","revision":row["revision"]},launch=False)
    finally:
        release.set()
    driver.join(15)
    assert not driver.is_alive()
    row=app.multi_runtime.view(owner.id,conv.id,cycle)
    assert row["status"]=="PAUSED",row
    assert row["cursor"]==1 and len(calls)==1
    # Change live configuration; the immutable cycle must still execute the old order.
    assert c.patch(base,headers=auth,json={"revision":1,"config":{**spec,"order":[b]}}).status_code==200
    app2=compose_service(database_url=require_database_url())
    c2=TestClient(create_app(app2))
    row=c2.get(path+"/"+str(cycle),headers=auth).json()
    assert row["status"]=="PAUSED" and row["cursor"]==1
    assert c2.post(path+"/"+str(cycle),headers=auth,json={"action":"resume","revision":row["revision"]-1}).status_code==409
    res=c2.post(path+"/"+str(cycle),headers=auth,json={"action":"resume","revision":row["revision"],"intervention":"REAL_USER_INTERVENTION"})
    assert res.status_code==200,res.text
    final=wait_state(app2.multi_runtime,owner.id,conv.id,cycle,{"COMPLETE"})
    assert final["status"]=="COMPLETE",final
    assert final["cursor"]==7 and [s["participant_id"] for s in final["steps"]]==order
    assert len({s["run_id"] for s in final["steps"]})==7
    assert [x[0] for x in calls]==["mock-alpha","mock-beta"]*3+["mock-alpha"]
    for index,(provider,messages,kwargs) in enumerate(calls):
        raw=str(messages)
        assert "PRIVATE_BIO_SENTINEL" not in raw and "PRIVATE_THREAD_SENTINEL" not in raw
        assert kwargs["tools"] is None and kwargs["max_tokens"]<=256
        assert kwargs["temperature"]==(0.2 if provider=="mock-alpha" else 0.8)
        if index:
            assert f"ANSWER_{index}" in raw and "REAL_USER_INTERVENTION" in raw
            assert "INITIAL_USER_ANCHOR" in raw
    assert final["participant_usage"][a]["calls"]==4
    assert final["participant_usage"][b]["calls"]==3
    assert final["participant_usage"][a]["input_tokens"]==400
    assert final["participant_usage"][b]["output_tokens"]==30
    messages=c2.get(f"/conversations/{conv.id}/messages",headers=auth).json()["messages"]
    users=[m for m in messages if m["role"]=="user"]
    assistants=[m for m in messages if m["role"]=="assistant"]
    assert [m["content"] for m in users]==["INITIAL_USER_ANCHOR","REAL_USER_INTERVENTION"]
    assert [m["speaker"]["participant_id"] for m in assistants]==order
    assert c2.post(path+"/"+str(cycle),headers=auth,json={"action":"resume","revision":final["revision"]}).status_code==400
    assert len(calls)==7
    # Starting with an impossible estimate fails without calling either model.
    new=uuid4()
    low={**body,"cycle_id":str(new),"config_revision":2,"content":"low budget","max_cost_usd":0.00000001}
    row=app2.multi_runtime.start(owner.id,conv.id,low,launch=False)
    app2.multi_runtime.drive(owner.id,conv.id,new)
    failed=app2.multi_runtime.view(owner.id,conv.id,new)
    assert failed["status"]=="FAILED" and len(calls)==7
    # Status polling never launches the cycle.
    monkeypatch.setattr(app2,"ensure_executor",lambda *a,**k:pytest.fail("GET launched an executor"))
    assert c2.get(path,headers=auth).status_code==200


def test_pg_multi_stop_before_dispatch_and_reject_other_memory_modes(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    a,b=str(uuid4()),str(uuid4())
    spec={"participants":[{"id":a,"name":"A","color":"#112233","provider":"mock-alpha","model":"alpha-echo"},
                          {"id":b,"name":"B","color":"#223344","provider":"mock-beta","model":"beta-mirror"}],
          "order":[a,b],"memory":"shared"}
    app.multi_chat.save(owner.id,conv.id,0,spec)
    cycle=uuid4()
    body={"cycle_id":str(cycle),"content":"Hi","config_revision":1,"max_cost_usd":1,"consent_share_transcript":True}
    with pytest.raises(DomainError,match="fresh"):
        app.multi_runtime.start(owner.id,conv.id,body,launch=False)
    app.multi_chat.save(owner.id,conv.id,1,{**spec,"memory":"fresh"})
    row=app.multi_runtime.start(owner.id,conv.id,{**body,"config_revision":2},launch=False)
    stopped=app.multi_runtime.action(owner.id,conv.id,cycle,{"action":"stop","revision":row["revision"]},launch=False)
    assert stopped["status"]=="STOPPED"
    monkeypatch.setattr(app,"ensure_executor",lambda *a,**k:pytest.fail("Stopped cycle launched"))
    app.multi_runtime.drive(owner.id,conv.id,cycle)
    assert app.multi_runtime.view(owner.id,conv.id,cycle)["cursor"]==0
