"""Lot 16: chat-native delegation uses the actual ReAct and CallPort paths."""
import json
from uuid import uuid4

import pytest

from double_miroir.adapters.providers.base import CompletionResult, StreamChunk, ToolCallDelta
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.app.conversation import agentic
from double_miroir.app.conversation.cognition import choose_method
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.conversation.service import ConversationService
from double_miroir.domain.entities import Budget
from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.states import RunState


def route(text, intent=IntentRoute(), effort="auto", **kw):
    return agentic.select_route(text, intent, choose_method(text,intent,effort),effort,
                                enabled=True,**kw)


def test_strategy_is_proportionate_and_does_not_grant_mission_authority():
    assert route("Bonjour")["strategy"]=="direct"
    assert route("Cherche",IntentRoute(recherche_web=True))["strategy"]=="react"
    assert route("Recherche approfondie",IntentRoute(recherche_web=True,reason="deep research"))["strategy"]=="research"
    assert route("Délègue une critique de ce texte")["strategy"]=="delegated"
    assert route("Sans délégation, critique ce texte")["strategy"]=="direct"
    assert route("Délègue une critique",effort="rapide")["limit"]==0
    assert route("Délègue une critique",temporary=True)["limit"]==0
    assert route("Délègue une critique",route="mission-worker:text:fixture")["limit"]==0
    m=route("Crée une mission avec plusieurs agents")
    assert m["strategy"]=="mission_candidate" and m["limit"]==0
    assert route("Compare " + "des arguments " * 25,effort="approfondi")["strategy"]=="direct"
    assert route("Compare les alternatives sous contraintes et dépendances",effort="approfondi")["strategy"]=="delegated"
    assert route("Explique la délégation cognitive")["strategy"]=="direct"
    assert route("What is a subagent?")["strategy"]=="direct"
    assert route("Comment fonctionne la commande delegate ?",effort="approfondi")["strategy"]=="direct"


def create(svc, content, *, budget=None):
    owner,_=svc.bootstrap_profile(email=f"delegate-{uuid4()}@localhost",display_name="Delegate")
    conv=svc.create_conversation(profile_id=owner.id)
    run,_=svc.send_message(actor=owner.id,conversation_id=conv.id,content=content,
        provider="mock-beta",budget=budget,start_executor=False,max_output_tokens=1024)
    return owner,conv,run


def local():
    return ConversationService(inference=ChatInferenceConfig(enable_async_memory=False,
        enable_compaction=False,enable_intake_aux=False))


def tool_chunk(*payloads):
    return StreamChunk(text="",index=0,done=True,finish_reason="tool_calls",
        usage={"input_tokens":20,"output_tokens":10},tool_calls=[
            ToolCallDelta(id=f"call-{i}",name="agent-delegate",arguments=json.dumps(p))
            for i,p in enumerate(payloads)])


def final_chunk():
    yield StreamChunk(text="Contribution integrated",index=0)
    yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                      usage={"input_tokens":30,"output_tokens":10})


def test_real_delegate_and_bounded_continuation(monkeypatch):
    svc=local()
    owner,conv,prior=create(svc,"PRIVATE_HISTORY_SENTINEL")
    # Prior conversation content exists, but the delegate sees only its brief.
    list(svc.stream_run(prior.id))
    run,_=svc.send_message(actor=owner.id,conversation_id=conv.id,
        content="Délègue une critique de mon argument",provider="mock-beta",
        start_executor=False,max_output_tokens=1024)
    main,delegates=[],[]
    def complete(self,request):
        delegates.append(request)
        assert not request.tools
        assert "PRIVATE_HISTORY_SENTINEL" not in json.dumps(request.messages)
        assert "Délègue une critique" not in json.dumps(request.messages)
        return CompletionResult(text=json.dumps({"contribution":"COUNTEREXAMPLE",
            "limitations":"not verified"}),usage={"input_tokens":20,"output_tokens":10},finish_reason="stop")
    def stream(self,messages,**kwargs):
        main.append(messages)
        if len(main)==1:
            assert "agent-delegate" in json.dumps(kwargs["tools"])
            yield tool_chunk({"role":"critique","task":"Check premise","context":"A implies B"},
                {"role":"critique","task":"Check premise","context":"A implies B"},
                {"role":"analysis","task":"Alternative"},
                {"role":"writing","task":"Third forbidden"})
        else:
            assert "COUNTEREXAMPLE" in json.dumps(messages)
            assert "delegation_repeated_task" in json.dumps(messages)
            assert "delegation_limit" in json.dumps(messages)
            yield from final_chunk()
    monkeypatch.setattr(MockBetaProvider,"complete",complete)
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    list(svc.stream_run(run.id))
    done=svc.get_run(run.id)
    assert done.state==RunState.COMPLETE
    state=svc.orchestrator.working_memory(run.id)["agentic_route"]
    assert len(state["attempts"])==2 and all(a["status"]=="complete" for a in state["attempts"])
    assert len(delegates)==2 and len(main)==2
    phases=[r.phase for r in svc.call_port.records() if r.run_id==str(run.id)]
    assert phases==["main","agent.delegate","agent.delegate","main_after_tools"]
    assert done.budget.steps_used>=4 and done.budget.cost_usd_used>0
    assert not state["uncertain"]


def test_simple_and_mission_candidate_never_dispatch_delegate(monkeypatch):
    svc=local()
    def stream(self,messages,**kwargs):
        assert "agent-delegate" not in json.dumps(kwargs.get("tools"))
        yield from final_chunk()
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    for content,expected in [("Bonjour","direct"),("Crée une mission avec plusieurs agents","mission_candidate")]:
        _,_,run=create(svc,content)
        list(svc.stream_run(run.id))
        assert svc.orchestrator.working_memory(run.id)["agentic_route"]["strategy"]==expected
        assert not any(r.phase=="agent.delegate" for r in svc.call_port.records() if r.run_id==str(run.id))
    assert len([r for r in svc.call_port.records() if r.phase=="main"])==2


def test_denial_of_forged_scope_and_tools():
    svc=local()
    _,_,run=create(svc,"Bonjour")
    with pytest.raises(PolicyDeniedError):
        agentic.authorize(svc.orchestrator.working_memory(run.id),run,
                          {"run_id":str(run.id),"profile_id":str(run.profile_id),
                           "role":"critique","task":"test","tools":["shell"]})
    active=run.model_copy(update={"state":RunState.SYNTHESIZE})
    work={"command_route":"send","agentic_route":{"strategy":"delegated"},
          "announced_tools":["agent.delegate"]}
    payload={"run_id":str(run.id),"profile_id":str(run.profile_id),"role":"analysis","task":"test"}
    agentic.authorize(work,active,payload)
    for change in ({"profile_id":str(uuid4())},{"tools":["shell"]},{"role":"root"},{"context":"x"*6001}):
        with pytest.raises(PolicyDeniedError):
            agentic.authorize(work,active,{**payload,**change})


def test_invalid_delegate_is_not_evidence_and_no_hidden_retry(monkeypatch):
    svc=local(); _,_,run=create(svc,"Délègue une critique")
    seen=[]
    def stream(self,messages,**kwargs):
        seen.append(messages)
        if len(seen)==1:
            yield tool_chunk({"role":"critique","task":"Check"})
        else:
            assert "delegation_invalid_result" in json.dumps(messages)
            yield from final_chunk()
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"complete",lambda self,request:
        CompletionResult(text='{"permissions":"all"}',usage={"input_tokens":10,"output_tokens":10},finish_reason="stop"))
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state==RunState.COMPLETE
    assert svc.orchestrator.working_memory(run.id)["agentic_route"]["attempts"][0]["status"]=="invalid"
    assert len(seen)==2


def test_delegate_budget_refuses_before_aux_inference(monkeypatch):
    svc=local(); _,_,run=create(svc,"Délègue une critique",budget=Budget(max_steps=4,max_cost_usd=1))
    seen=[]
    def stream(self,messages,**kwargs):
        seen.append(messages)
        if len(seen)==1:
            yield tool_chunk({"role":"critique","task":"Check"})
        else:
            yield from final_chunk()
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"complete",lambda *a,**k: pytest.fail("No auxiliary call admitted"))
    list(svc.stream_run(run.id))
    assert not svc.orchestrator.working_memory(run.id)["agentic_route"]["attempts"]


def test_postgres_uncertain_delegate_stops_and_never_replays(monkeypatch,tmp_path):
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn=require_database_url()
    monkeypatch.setenv("DM_DATA_ROOT",str(tmp_path/"data"))
    svc=compose_service(database_url=dsn)
    _,_,run=create(svc,"Délègue une critique")
    seen=[]
    def stream(self,messages,**kwargs):
        seen.append("main")
        yield tool_chunk({"role":"critique","task":"Check"})
    def complete(self,request):
        seen.append("delegate")
        raise RuntimeError("Transport outcome unknown")
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"complete",complete)
    list(svc.stream_run(run.id))
    assert seen==["main","delegate"]
    assert svc.get_run(run.id).state==RunState.FAILED
    work=svc.orchestrator.working_memory(run.id)
    assert work["agentic_route"]["uncertain"]
    assert work["agentic_route"]["attempts"][0]["status"]=="uncertain"
    receipts=svc.chat_store.pg.fetchall("SELECT receipt FROM durable_tool_receipts WHERE run_id=%s",(str(run.id),))
    assert any(r[0]["tool_name"]=="agent.delegate" and r[0]["status"]=="pending" for r in receipts)
    other=compose_service(database_url=dsn)
    list(other.stream_run(run.id))
    assert seen==["main","delegate"] and other.get_run(run.id).state==RunState.FAILED
