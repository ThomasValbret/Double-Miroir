"""P1-B: deterministic local witnesses for research argument and final-call contracts."""
from uuid import uuid4

import pytest

from double_miroir.app.context.continuations import final_synthesis_messages
from double_miroir.app.tools.wire import normalize_tool_arguments
from double_miroir.app.tools.builtin import build_read_tool_stack
from double_miroir.domain.entities import Source, SourceKind, SourceSpan


def test_research_evidence_decimal_string_normalization_is_narrow():
    assert normalize_tool_arguments("research.evidence",{"max_chars":"2000"})=={"max_chars":2000}
    for value in ("0","8001","1.5","2k"," 2000","1e3",True,-1):
        assert normalize_tool_arguments("research.evidence",{"max_chars":value})["max_chars"]==value
    assert normalize_tool_arguments("workspace.read",{"max_chars":"2000"})=={"max_chars":"2000"}


def test_read_and_cite_exact_exposed_span_with_total_text_budget():
    stack=build_read_tool_stack()
    owner,run=uuid4(),uuid4()
    source=Source(uri="https://example.org/atlas",title="Atlas",kind=SourceKind.WEB,
        profile_id=owner,metadata={"family":"web_public","provider":"page_fetch","stub":False})
    spans=[]
    for i in range(8):
        text="ATLAS-629 " + ("source excerpt " * 100)
        span=SourceSpan(source_id=source.id,start=i*len(text),end=(i+1)*len(text),text=text)
        stack.evidence.record(source=source,span=span,run_id=run,tool_name="research.deep")
        spans.append(span)
    identity={"run_id":str(run),"profile_id":str(owner)}
    def invoke(tool,payload):
        return stack.invoker.invoke(tool,{**identity,**payload},run_id=run).output
    for value in (0,8001,True,"abc"):
        assert not invoke("research.evidence",{"source_id":str(source.id),"max_chars":value})["ok"]
    assert not invoke("research.evidence",{"max_chars":2000})["ok"]
    result=invoke("research.evidence",normalize_tool_arguments("research.evidence",
        {"source_id":str(source.id),"max_chars":"80"}))
    assert result["ok"] and result["truncated"]
    assert sum(len(s["text"]) for s in result["spans"])<=80
    clip=result["spans"][0]
    citation=invoke("evidence.cite",{"span_id":clip["span_id"],"claim":"ATLAS-629","quote":"ATLAS-629"})
    assert citation["ok"] and citation["verification"]=="exact_quote_only"
    assert not invoke("evidence.cite",{"span_id":clip["span_id"],"claim":"Invented","quote":"NOT EXPOSED"})["ok"]


def test_final_instruction_does_not_change_native_pairs_or_grant_tools():
    messages=[{"role":"system","layer":"system","content":"POLICY"},
              {"role":"user","layer":"current","content":"Question"},
              {"role":"assistant","tool_calls":[{"id":"call-1"}]},
              {"role":"tool","tool_call_id":"call-1","content":"receipt"}]
    result=final_synthesis_messages(messages,"tool_budget_exhausted")
    assert result[1:]==messages
    assert result[0]["role"]=="system" and "No more tools" in result[0]["content"]
    assert final_synthesis_messages(result,"other")==result
