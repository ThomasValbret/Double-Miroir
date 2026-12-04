"""Lot 22: inspect actual serialized context, not merely configured mode."""
import json
from uuid import uuid4, UUID
from dataclasses import replace

import pytest
from double_miroir.adapters.providers.base import StreamChunk, CompletionResult
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.app.conversation.multi_chat import provider_family
from double_miroir.domain.entities import MemoryKind, PreferenceOrigin
from double_miroir.domain.errors import DomainError


def test_provider_family_and_policy():
    from double_miroir.app.conversation.multi_memory import MultiMemory
    from double_miroir.app.memory.policy import resolve_memory_policy
    assert provider_family("openai_compatible-example")=="openai-compatible"
    assert provider_family("openai")=="openai"
    for mode in ("shared","provider","biography","fresh"):
        base=resolve_memory_policy(memory_policy="off")
        effective=MultiMemory.policy(base,mode)
        assert not effective.allow_read and not effective.allow_write
    with pytest.raises(DomainError):
        MultiMemory.mode({"memory_mode":"provider"})


def test_pg_multi_memory_modes_receipts_and_revocation(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    actor=owner.id
    app.inference=replace(app.inference,enable_async_memory=False,enable_intake_aux=False,
        enable_compaction=False,enable_cognitive_aux=False,enable_suggestions=False,enable_async_postprocess=False)
    calls=[]
    def stream(self,messages,**kwargs):
        calls.append((self.pack.provider,str(messages)))
        yield StreamChunk(text="NEUTRAL_REPLY",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                         usage={"input_tokens":100,"output_tokens":10,"cached_tokens":0})
    monkeypatch.setattr(MockAlphaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    def remember(content,subject,**kw):
        return app.memory.write(actor=actor,profile_id=actor,kind=MemoryKind.SEMANTIC,
              content=content,subject_key=subject,**kw).item
    def source(provider,marker,pid=None,temporary=False):
        thread=app.create_conversation(profile_id=actor,project_id=pid,temporary=temporary)
        text="Sentinelle "+marker
        run,msg=app.send_message(actor=actor,conversation_id=thread.id,provider=provider,
                                 content=text,max_output_tokens=256,start_executor=False)
        list(app.stream_run(run.id))
        assert app.get_run(run.id).state.value=="COMPLETE"
        return thread,run,msg
    def learned(provider,marker,pid=None,stored_project=None):
        thread,run,msg=source(provider,marker,pid)
        item=remember("Sentinelle "+marker,"inferred:profile:"+marker+":value",
                preference_origin=PreferenceOrigin.INFERRED,origin="inferred",project_id=stored_project,
                conversation_id=thread.id,scope="project" if stored_project else "profile",
                source_message_id=msg.id,source_span=msg.content,
                provenance={"run_id":str(run.id)})
        return thread,run,msg,item
    alpha=learned("mock-alpha","ALPHA_RECEIPT")
    beta=learned("mock-beta","BETA_RECEIPT")
    archived=learned("mock-alpha","ARCHIVED_RECEIPT")
    app.lifecycle.conversation(actor,archived[0].id,archived[0].lifecycle_revision,"archive")
    forgotten=learned("mock-alpha","FORGOTTEN_RECEIPT")
    app.memory.forget(forgotten[3].id,actor=actor)
    foreign=app.create_project(owner_profile_id=actor,name="Other private project")
    learned("mock-alpha","FOREIGN_RECEIPT",foreign.id)  # deliberately global row, private provenance
    remember("Sentinelle GLOBAL_EXPLICIT","explicit:profile:global:value",preference_origin=PreferenceOrigin.EXPLICIT)
    remember("Sentinelle UNVERIFIED_RECEIPT","inferred:profile:unverified:value",origin="inferred",
             preference_origin=PreferenceOrigin.INFERRED)
    from starlette.testclient import TestClient
    from double_miroir.adapters.http import create_app
    c=TestClient(create_app(app));auth={"Authorization":"Bearer "+token}
    assert c.patch("/settings/chat-preferences",headers=auth,
                  json={"revision":0,"patch":{"biography":"PRIVATE_BIO_22"}}).status_code==200
    a,b=str(uuid4()),str(uuid4())
    participants=[{"id":a,"name":"Alpha","color":"#315d86","provider":"mock-alpha","model":"alpha-echo","max_output_tokens":256},
                  {"id":b,"name":"Beta","color":"#80512f","provider":"mock-beta","model":"beta-mirror","max_output_tokens":256}]
    def cycle(mode,pid=None,content="Sentinelle"):
        thread=app.create_conversation(profile_id=actor,project_id=pid)
        spec={"participants":participants,"order":[a,b],"memory":mode}
        app.multi_chat.save(actor,thread.id,0,spec)
        cycle_id=uuid4()
        body={"cycle_id":str(cycle_id),"content":content,"config_revision":1,"max_cost_usd":1,
              "consent_share_transcript":True,"consent_share_memory":True}
        if mode!="fresh":
            with pytest.raises(DomainError,match="consent"):
                app.multi_runtime.start(actor,thread.id,{**body,"consent_share_memory":False},launch=False)
        calls.clear()
        app.multi_runtime.start(actor,thread.id,body,launch=False)
        app.multi_runtime.drive(actor,thread.id,cycle_id)
        row=app.multi_runtime.view(actor,thread.id,cycle_id)
        assert row["status"]=="COMPLETE",row
        assert len(calls)==2
        return thread,row,[raw for _,raw in calls]
    for mode in ("shared","provider","biography","fresh"):
        _,_,raw=cycle(mode)
        for i,s in enumerate(raw):
            assert ("PRIVATE_BIO_22" in s)==(mode in {"shared","biography"})
            assert ("GLOBAL_EXPLICIT" in s)==(mode=="shared")
            assert ("ALPHA_RECEIPT" in s)==(mode=="shared" or (mode=="provider" and i==0))
            assert ("BETA_RECEIPT" in s)==(mode=="shared" or (mode=="provider" and i==1))
            for forbidden in ("ARCHIVED_RECEIPT","FORGOTTEN_RECEIPT","FOREIGN_RECEIPT","UNVERIFIED_RECEIPT"):
                assert forbidden not in s
    off=app.create_project(owner_profile_id=actor,name="off",memory_policy="off")
    _,_,raw=cycle("shared",off.id)
    assert all(not any(x in s for x in ("GLOBAL_EXPLICIT","PRIVATE_BIO_22","ALPHA_RECEIPT","BETA_RECEIPT")) for s in raw)
    # Live check rejects archive after assembly before a main provider call.
    thread,row,_=cycle("provider")
    rid=UUID(row["steps"][0]["run_id"])
    run=app.get_run(rid);working=app.orchestrator.working_memory(rid)
    assert any(r["id"]==str(alpha[3].id) for r in working["memory_recalled"])
    app.lifecycle.conversation(actor,alpha[0].id,alpha[0].lifecycle_revision,"archive")
    with pytest.raises(DomainError,match="revoked"):
        app.multi_memory.before_dispatch(run,working)


def test_pg_provider_extract_is_partitioned_and_counted(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    actor=owner.id
    app.inference=replace(app.inference,enable_async_memory=True)
    main_calls=[]; aux_calls=[]
    quote="Je préfère la couleur indigo"
    def stream(self,messages,**kwargs):
        main_calls.append(self.pack.provider)
        yield StreamChunk(text="OK",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                          usage={"input_tokens":100,"output_tokens":10,"cached_tokens":0})
    def complete(self,request):
        aux_calls.append(self.pack.provider)
        return CompletionResult(text=json.dumps({"items":[{"type":"preference","entite":"user",
            "attribut":"couleur","valeur":"indigo","citation":quote,"confiance":"haute","portee":"profile"}]}),
            usage={"input_tokens":100,"output_tokens":30},finish_reason="stop")
    for cls in (MockAlphaProvider,MockBetaProvider):
        monkeypatch.setattr(cls,"stream",stream)
        monkeypatch.setattr(cls,"complete",complete)
    a,b=str(uuid4()),str(uuid4())
    spec={"participants":[{"id":a,"name":"A","color":"#112233","provider":"mock-alpha","model":"alpha-echo","max_output_tokens":256},
                         {"id":b,"name":"B","color":"#223344","provider":"mock-beta","model":"beta-mirror","max_output_tokens":256}],
          "order":[a,b,a],"memory":"provider"}
    app.multi_chat.save(actor,conv.id,0,spec)
    cid=uuid4()
    app.multi_runtime.start(actor,conv.id,{"cycle_id":str(cid),"content":quote,"config_revision":1,"max_cost_usd":1,
        "consent_share_transcript":True,"consent_share_memory":True},launch=False)
    app.multi_runtime.drive(actor,conv.id,cid)
    row=app.multi_runtime.view(actor,conv.id,cid)
    assert row["status"]=="COMPLETE",row
    assert main_calls==["mock-alpha","mock-beta","mock-alpha"]
    assert aux_calls==["mock-alpha","mock-beta"]
    assert row["participant_usage"][a]["calls"]==3 and row["participant_usage"][b]["calls"]==2
    learned=app.memory.manage(actor=actor,project_id=project.id)
    assert len(learned)==2 and {m.provenance["multi_memory_family"] for m in learned}=={"mock-alpha","mock-beta"}
    assert all(m.project_id==project.id and m.provenance["run_id"] for m in learned)
    assert app.memory.search(actor=actor,profile_id=actor,project_id=project.id,query="indigo")==[]
    for family in ("mock-alpha","mock-beta"):
        rows=app.memory.search(actor=actor,profile_id=actor,project_id=project.id,query="indigo",provider_family=family)
        assert len(rows)==1 and rows[0].provenance["multi_memory_family"]==family
