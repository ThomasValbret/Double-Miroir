"""Offline investigation contracts."""
from double_miroir.app.research import deep_search
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.domain.entities import Source, SourceKind, SourceSpan, ResearchBudget

def page(uri,text,**kw):
    s=Source(uri=uri,title=uri,kind=SourceKind.WEB,profile_id=kw.get("profile_id"),
             project_id=kw.get("project_id"),metadata={"family":"web_public","provider":"page_fetch","stub":False})
    return s,SourceSpan(source_id=s.id,start=0,end=len(text),text=text)

def test_single_page_mirrors_do_not_complete(monkeypatch):
    def fetch(family,query,**kw):
        text="Atlas latency measured during a controlled trial with samples from several systems."
        return [page("https://a.example/p?utm_source=x",text,**kw),
                page("https://a.example/p#section",text,**kw),page("https://mirror.example/p",text,**kw)]
    monkeypatch.setattr(deep_search,"search_family",fetch)
    res=DeepResearchService().run("Atlas latency",families=["web_public"],budget=ResearchBudget(max_queries=4))
    assert len(res.query_log)>1 and len(res.sources)==1
    assert res.stop_reason.value!="coverage_met"
    assert res.investigation["diversity_ratio"]==0 and res.query_log[0]["duplicates"]==2

def test_diverse_read_candidates_can_stop(monkeypatch):
    def fetch(family,query,**kw):
        return [page("https://one.example/p","Atlas latency measured 45 milliseconds during load.",**kw),
                page("https://two.example/p","Atlas latency benchmark reported 47 milliseconds in trial.",**kw)]
    monkeypatch.setattr(deep_search,"search_family",fetch)
    res=DeepResearchService().run("Atlas latency",families=["web_public"])
    assert res.stop_reason.value=="coverage_met"
    assert res.investigation["diversity_ratio"]==1
    assert res.investigation["semantic_verification"] is False

def test_gap_followup_resume(monkeypatch):
    queries=[]
    def fetch(family,query,**kw):
        queries.append(query)
        return [page("https://a.example/atlas","Atlas latency benchmark result",**kw)]
    monkeypatch.setattr(deep_search,"search_family",fetch)
    svc=DeepResearchService()
    q="Atlas latency; memory consumption"
    first=svc.run(q,families=["web_public"],budget=ResearchBudget(max_queries=1))
    second=svc.run(q,job_id=first.job_id,budget=ResearchBudget(max_queries=3))
    assert second.query_log[:1]==first.query_log
    assert any("memory consumption" in x and "Atlas" in x for x in queries[1:])
    assert second.investigation["read_ratio"]<1

def test_demo_does_not_count_as_public_evidence(monkeypatch):
    monkeypatch.setattr(deep_search,"search_family",
        lambda f,q,**kw:[page("https://example.invalid/a","Atlas latency",**kw)])
    res=DeepResearchService().run("Atlas latency",families=["corpus"])
    assert res.sources[0]["stub"] and res.investigation["detail"]=="demo_only"
    assert res.stop_reason.value!="coverage_met"

def test_cancel_before_query(monkeypatch):
    def fail(*a,**kw):
        raise AssertionError("query must not run")
    monkeypatch.setattr(deep_search,"search_family",fail)
    svc=DeepResearchService()
    res=svc.run("Atlas",families=["web_public"],cancel_check=lambda:True)
    assert res.outcome.value=="annulation" and not res.query_log
    assert svc.workers.get(res.job_id).status.value=="cancelled"


def test_public_engine_status_distinguishes_empty_from_failure(monkeypatch):
    from double_miroir.app.research.web_public import PublicWebBackend, set_public_backend
    from double_miroir.app.research.investigation import ENGINE_TRACE
    for status,expected in [(503,"unavailable"),(200,"empty")]:
        def fetch(url):
            if "duckduckgo" in url:
                return status,"text/html","No results" if status==200 else "error"
            return status,"application/json",'["q",[],[],[]]' if status==200 else "error"
        backend=PublicWebBackend(fetch_fn=fetch,allow_network=False,stub_fallback=False)
        set_public_backend(backend)
        try:
            res=DeepResearchService().run("Atlas latency",families=["web_public"],
                budget=ResearchBudget(max_queries=2))
            assert res.query_log[0]["status"]==expected
            assert res.investigation["detail"]==("engine_unavailable" if status==503 else "no_sources")
        finally:
            set_public_backend(None)

def test_citation_requires_exact_read_and_scope():
    from uuid import uuid4
    from double_miroir.app.tools.builtin import build_read_tool_stack
    stack=build_read_tool_stack()
    owner,run=uuid4(),uuid4()
    source,span=page("https://example.org/a","Atlas latency measured 45 milliseconds.",profile_id=owner)
    stack.evidence.record(source=source,span=span,run_id=run,tool_name="research.deep")
    identity={"run_id":str(run),"profile_id":str(owner)}
    payload={**identity,"span_id":str(span.id),"claim":"Atlas latency was 45 ms.",
             "quote":"45 milliseconds"}
    assert not stack.invoker.invoke("evidence.cite",payload,run_id=run).output["ok"]
    exposed=stack.invoker.invoke("research.evidence",{**identity,"span_id":str(span.id)},run_id=run).output
    assert exposed["ok"]
    assert not stack.invoker.invoke("evidence.cite",{**payload,"quote":"99 milliseconds"},run_id=run).output["ok"]
    citation=stack.invoker.invoke("evidence.cite",payload,run_id=run).output
    assert citation["ok"] and citation["verification"]=="exact_quote_only"
    assert not stack.invoker.invoke("evidence.cite",{**payload,"run_id":str(uuid4())},run_id=uuid4()).output["ok"]


def test_model_planner_cannot_change_family_or_lose_topic():
    from double_miroir.app.research.investigation import aspects_for, merge_plan
    from double_miroir.app.research.sources import diversify_query_plan
    q="Atlas latency; memory consumption"
    plan=diversify_query_plan(q,families=["web_public"])
    advice={"axes":[{"family":"web_public","query":"Atlas memory consumption benchmark",
                     "label":"memory consumption"},
                    {"family":"connector","query":"Atlas private notes","label":"Atlas"},
                    {"family":"web_public","query":"unrelated recipe","label":"recipe"}]}
    merged,n=merge_plan(q,["web_public"],aspects_for(q),plan,advice)
    assert n==1 and merged[0]==plan[0]
    assert merged[1]["query"]=="Atlas memory consumption benchmark"
    assert all(x["family"]=="web_public" for x in merged)
    assert all(x in merged for x in plan)


def test_chat_deep_planner_is_called_once(monkeypatch):
    from uuid import uuid4
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.app.conversation.service import ConversationService
    from double_miroir.app.conversation.inference import ChatInferenceConfig
    def complete(self,request):
        return CompletionResult(text='{"axes":[{"label":"Atlas latency","family":"web_public","query":"Atlas latency benchmark"}]}',
                                usage={"input_tokens":20,"output_tokens":20})
    monkeypatch.setattr(MockAlphaProvider,"complete",complete)
    monkeypatch.setattr(deep_search,"search_family",lambda *a,**kw:[])
    svc=ConversationService(inference=ChatInferenceConfig(enable_async_memory=False,
        enable_compaction=False,enable_intake_aux=False))
    owner,_=svc.bootstrap_profile(email=f"research-{uuid4()}@test.local",display_name="Test")
    conv=svc.create_conversation(profile_id=owner.id)
    run,_=svc.send_message(conversation_id=conv.id,actor=owner.id,
        content="Recherche approfondie sur Atlas latency",provider="mock-alpha",start_executor=False)
    list(svc.stream_run(run.id))
    work=svc.orchestrator.working_memory(run.id)
    assert work["research_planner_status"]=="proposal_received"
    assert sum(r.phase=="research.plan" for r in svc.call_port.records() if r.run_id==str(run.id))==1
    outputs=[o["output"] for o in work.get("tool_observations",[]) if o["tool"]=="research.deep" and o.get("ok")]
    assert outputs and outputs[0]["investigation"]["planning"]["mode"]=="hybrid"
