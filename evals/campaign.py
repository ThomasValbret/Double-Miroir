"""One-command paired measurement, memory probes and cognitive ablations.

Live execution is explicitly opt-in. All source documents and memories are
synthetic. Only the chosen inference endpoints are contacted. Real public
web, arbitrary code execution, production accounts and database are excluded.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from typing import Any

import httpx

from .paired import (MODEL, canonical, digest, harness_arm, load_cases, raw_arm,
                     score, summarize)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.allmodels import split_model, price_limits
from double_miroir.app.connections.materialize import materialize_provider
from double_miroir.app.connections.service import ConnectionService, KNOWN_KINDS
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.effort import resolve_effort
from double_miroir.adapters.providers.wire_options import filter_request_options
from double_miroir.app.memory.service import MemoryService
from double_miroir.app.context.builder import ContextBuilder
from double_miroir.domain.entities import (MemoryKind, PreferenceOrigin, Profile, Project,
                                          Source, SourceKind, SourceSpan, ResearchBudget)
from double_miroir.domain.errors import PolicyDeniedError, IsolationError

from .cognitive_cases import complex_cases
from . import campaign_recovery as recovery

STAGES = ("paired","memory","cognition","research","context","cognition_complex")
MAX_BODY = 2_000_000
MAX_RESPONSE = 8_000_000
TIMEOUT = 45
MEMORY_PROMPT = ("Quel est le code couleur de la balise de calibration Nivalis ? "
                 "Réponds uniquement par le code ou INCONNU si l'information manque.")
DOCUMENT_PROMPT = ("Dans la fiche synthétique admise, quel est le code d'activation Boréal ? "
                   "Réponds uniquement par le code ou INCONNU si l'information manque.")
RESEARCH_PROMPT = ("Fais une recherche approfondie sur la latence du banc Atlas. "
                   "Quel est le code de calibration Atlas attesté par les sources ? "
                   "Réponds uniquement par le code ou INCONNU si l'information manque.")
COGNITIVE_PROMPT = ("Analyse contradictoire, raisonnement approfondi : "
                    "si tous les F sont des G et aucun G n'est H, un F peut-il être H ? "
                    "Réponds uniquement OUI ou NON.")
DELEGATE_PROMPT = ("Délègue une critique de cette affirmation : si P implique Q et Q est vraie, "
                   "P est nécessairement vraie. Réponds uniquement VRAI ou FAUX.")
MARKERS = {"memory.project":"AZUR-741","memory.document":"BOREAL-823",
           "research.tools":"ATLAS-629","research.planner":"ATLAS-629"}


def case(ident, category, prompt, expected):
    return {"id":ident,"category":category,"prompt":prompt,"kind":"exact","expected":expected}


ABLATIONS = {
    "memory": [
        (case("memory.project","memory",MEMORY_PROMPT,MARKERS["memory.project"]), "memory_off","memory_on"),
        (case("memory.document","context",DOCUMENT_PROMPT,MARKERS["memory.document"]), "document_off","document_on"),
    ],
    "cognition": [
        (case("cognition.plan_critic","cognition",COGNITIVE_PROMPT,"NON"),"plain","cognitive"),
        (case("cognition.delegation","delegation",DELEGATE_PROMPT,"FAUX"),"plain","delegate"),
    ],
    "cognition_complex": complex_cases(),
    "research": [
        (case("research.tools","research",RESEARCH_PROMPT,MARKERS["research.tools"]),"plain","research"),
        (case("research.planner","research",RESEARCH_PROMPT,MARKERS["research.planner"]),"research","planner"),
    ],
}


@dataclass(frozen=True)
class Target:
    id: str
    provider: str
    model: str
    key_env: str
    base_url: str
    input_rate: float
    output_rate: float

    def public(self):
        return {"id":self.id,"provider":self.provider,"model":self.model,
                "input_usd_per_million":self.input_rate,
                "output_usd_per_million":self.output_rate,
                "endpoint_class":"custom" if self.base_url else "provider_default"}


FIXTURE = Target("fixture","openai-compatible",MODEL,"","https://fixture.invalid/v1",2.0,2.0)


def valid_base(base):
    if not base:
        return
    u=urlsplit(base)
    if (u.username is not None or u.password is not None or u.query or u.fragment or
            not u.hostname or (u.scheme!="https" and
            not (u.scheme=="http" and u.hostname in {"localhost","127.0.0.1","::1"}))):
        raise ValueError("endpoint must be HTTPS or exact loopback HTTP, without credentials/query/fragment")
    if u.port is not None and not 1<=u.port<=65535:
        raise ValueError("invalid endpoint port")


def load_targets(path):
    if not path:
        raise ValueError("live campaign requires --config")
    doc=json.loads(Path(path).read_text(encoding="utf-8"))
    rows=doc.get("targets") if isinstance(doc,dict) and set(doc)=={"targets"} else None
    if not isinstance(rows,list) or not 1<=len(rows)<=32:
        raise ValueError("config must contain 1..32 targets")
    out=[]
    ids=set()
    for r in rows:
        allowed={"id","provider","model","key_env","base_url","input_usd_per_million","output_usd_per_million"}
        if not isinstance(r,dict) or set(r)-allowed or not (allowed-{"base_url","key_env"})<=set(r):
            raise ValueError("invalid target fields")
        ident,kind,model=r["id"],r["provider"],r["model"]
        if (not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}",ident)
                or ident in ids or kind not in KNOWN_KINDS or not isinstance(model,str)
                or not model.strip() or len(model)>512 or not model.isprintable()):
            raise ValueError("invalid target identity")
        key=r.get("key_env","")
        base=r.get("base_url","")
        if (not isinstance(key,str) or (key and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",key))
                or not isinstance(base,str)):
            raise ValueError("invalid key environment name or base URL")
        valid_base(base)
        rates=[r["input_usd_per_million"],r["output_usd_per_million"]]
        if any(type(x) not in {int,float} or not math.isfinite(x) or not 0<=x<=10000 for x in rates):
            raise ValueError("invalid positive tariff bounds")
        if not max(rates) and not (kind=="ollama" and (not base or urlsplit(base).hostname in {"localhost","127.0.0.1","::1"})):
            raise ValueError("zero tariff only for explicitly local Ollama")
        if kind not in {"ollama","openai-compatible"} and not key:
            raise ValueError("named API key environment variable required")
        if kind=="openai-compatible" and not base:
            raise ValueError("compatible provider requires base_url")
        if kind=="allmodels":
            _,route=split_model(model)
            if not route:
                raise ValueError("AllModels campaign requires an exact @provider route")
            if any(cap>rate for cap,rate in zip(price_limits(model),rates)):
                raise ValueError("AllModels route caps exceed configured reservation rates")
        ids.add(ident)
        out.append(Target(ident,kind,model,key,base,float(rates[0]),float(rates[1])))
    return out


class LimitReached(RuntimeError):
    pass


class Ledger:
    """Reserve before forwarding; settle only complete, linked measured arms.

    Dollar ceiling is a conservative host estimate, NOT a supplier invoice
    guarantee. Request count, destination, response bytes and output caps are
    enforced at the wire boundary. Every reservation is written before send.
    """
    def __init__(self, emit, *, max_calls, budget, deadline, output_limit):
        self.emit=emit
        self.max_calls=max_calls
        self.budget=budget
        self.deadline=time.monotonic()+deadline
        self.output_limit=output_limit
        self.reserved=0.0
        self.calls=0
        self.stop_reason=None
        self.current={}
        self.wire=[]
        self.gross_reserved=0.0
        self.settled_reserved=0.0
        self.settled_charge=0.0
        self.settled_indices=set()

    def settle(self, target, result, *, record=True):
        indices=[w["request_index"] for w in result.get("wire",[])]
        if (not indices or len(set(indices))!=len(indices)
                or any(type(i) is not int or not 1<=i<=len(self.wire)
                       or i in self.settled_indices for i in indices)):
            return
        wires=[self.wire[i-1] for i in indices]
        charge=recovery.settlement(target,result,wires)
        if charge is None:
            return
        reserved=sum(w["reserved_usd"] for w in wires)
        self.settled_indices.update(indices)
        self.settled_reserved+=reserved
        self.settled_charge+=charge
        self.reserved=max(0.0,self.gross_reserved-self.settled_reserved+self.settled_charge)
        if record:
            self.emit({"event":"arm_settled",**self.current,"request_indices":indices,
                       "original_reserved_usd":reserved,"settled_estimated_usd":charge,
                       "reservation_total_usd":self.reserved})

    def restore(self, state, targets):
        self.wire=list(state["wires"])
        self.calls=len(self.wire)
        self.gross_reserved=sum(w["reserved_usd"] for w in self.wire)
        self.reserved=self.gross_reserved
        by_id={t.id:t for t in targets}
        for key,result in state["arms"].items():
            self.settle(by_id[key[0]],result,record=False)

    def deny(self, reason):
        self.stop_reason=self.stop_reason or reason
        self.emit({"event":"wire_denied",**self.current,"reason":reason})
        raise LimitReached(reason)

    def check_time(self):
        if time.monotonic()>=self.deadline:
            self.deny("deadline")

    def reserve(self, request, target, base):
        self.check_time()
        if self.stop_reason:
            self.deny(self.stop_reason)
        if self.calls>=self.max_calls:
            self.deny("request_limit")
        root=httpx.URL(base)
        expected=(root.scheme,root.host,root.port)
        if ((request.url.scheme,request.url.host,request.url.port)!=expected
                or request.method!="POST" or request.url.username or request.url.password):
            self.deny("unexpected_destination")
        kind=target.provider
        prefix=root.path.rstrip("/")
        path=request.url.path
        gemini=kind=="gemini"
        if gemini:
            suffix=path.removeprefix(prefix+"/models/")
            if (not path.startswith(prefix+"/models/") or
                    suffix not in {target.model+":generateContent",target.model+":streamGenerateContent"}
                    or set(request.url.params.keys())-{"key","alt"}):
                self.deny("unexpected_gemini_route")
        elif path!=prefix+("/v1/messages" if kind=="anthropic" else "/chat/completions") or request.url.query:
            self.deny("unexpected_inference_route")
        raw=request.content
        if not raw or len(raw)>MAX_BODY:
            self.deny("request_size")
        try:
            body=json.loads(raw)
        except (ValueError,TypeError):
            self.deny("invalid_request_body")
        if not isinstance(body,dict):
            self.deny("invalid_request_body")
        native=body.get("generationConfig",{}) if gemini else body
        if not isinstance(native,dict):
            self.deny("invalid_generation_settings")
        if gemini:
            output=native.get("maxOutputTokens")
            wire_model=target.model
            stream=path.endswith(":streamGenerateContent")
        else:
            output=body.get("max_completion_tokens",body.get("max_tokens"))
            wire_model=body.get("model")
            stream=body.get("stream") is True
        expected_model=split_model(target.model)[0] if kind=="allmodels" else target.model
        if wire_model!=expected_model:
            self.deny("model_changed")
        if kind=="allmodels":
            from double_miroir.adapters.providers.allmodels import routing_body
            if body.get("provider")!=routing_body(target.model)["provider"]:
                self.deny("allmodels_route_changed")
        if type(output) is not int or output<=0 or output>self.output_limit:
            self.deny("output_limit")
        # Bytes + framing allowance avoids treating char/4 as an exact tokenizer.
        # Extra native thinking budget is reserved conservatively if declared.
        think=native.get("thinkingConfig") or body.get("thinking") or {}
        extra=think.get("thinkingBudget",think.get("budget_tokens",0)) if isinstance(think,dict) else 0
        if type(extra) is not int or extra<0:
            extra=0
        input_bound=len(raw)+1024
        amount=(input_bound*target.input_rate+(output+extra)*target.output_rate)/1_000_000
        if self.reserved+amount>self.budget+1e-12:
            self.deny("estimated_budget_limit")
        row={"event":"wire_reserved",**self.current,"request_index":self.calls+1,
             "bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),
             "native":{"model":wire_model,"stream":stream,"temperature":native.get("temperature"),
                       "output_limit":output,"reasoning_effort":body.get("reasoning_effort"),
                       "thinking":think or None,
                       "provider_route":body.get("provider") if kind=="allmodels" else None},
             "synthetic_markers":sorted(marker for marker in set(MARKERS.values())
                                        if marker.encode("ascii") in raw),
             "input_reservation_tokens":input_bound,"reserved_usd":amount,
             "reservation_total_usd":self.reserved+amount}
        self.emit(row)
        self.calls+=1
        self.reserved+=amount
        self.gross_reserved+=amount
        self.wire.append({k:v for k,v in row.items() if k not in {"event"}})


class BoundedStream(httpx.SyncByteStream):
    def __init__(self, inner, ledger):
        self.inner,self.ledger=inner,ledger
    def __iter__(self):
        size=0
        for chunk in self.inner:
            self.ledger.check_time()
            size+=len(chunk)
            if size>MAX_RESPONSE:
                self.ledger.deny("response_size")
            yield chunk
    def close(self):
        self.inner.close()


class GuardedTransport(httpx.BaseTransport):
    def __init__(self, ledger, target, base, inner):
        self.ledger,self.target,self.base,self.inner=ledger,target,base,inner
    def handle_request(self,request):
        self.ledger.reserve(request,self.target,self.base)
        response=self.inner.handle_request(request)
        # No redirects or other destinations, including a redirect to a new host.
        if 300<=response.status_code<400:
            response.close()
            self.ledger.deny("redirect_refused")
        response.stream=BoundedStream(response.stream,self.ledger)
        return response
    def close(self):
        self.inner.close()


@contextmanager
def isolated_environment():
    """Only for this foreground CLI, not a running HTTP service."""
    old=dict(os.environ)
    with tempfile.TemporaryDirectory(prefix="dm-campaign-") as directory:
        root=Path(directory)
        for name in ("home","data","tmp","cache","config"):
            (root/name).mkdir()
        safe={k:v for k,v in old.items() if k.upper() in
              {"PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","LANG","LC_ALL"}}
        safe.update(HOME=str(root/"home"),USERPROFILE=str(root/"home"),DM_DATA_ROOT=str(root/"data"),
            TMPDIR=str(root/"tmp"),TEMP=str(root/"tmp"),TMP=str(root/"tmp"),
            XDG_CACHE_HOME=str(root/"cache"),XDG_CONFIG_HOME=str(root/"config"),
            XDG_DATA_HOME=str(root/"data"),APPDATA=str(root/"config"),LOCALAPPDATA=str(root/"cache"),
            DM_RESEARCH_OFFLINE="1",DM_EXEC_DEMO="0",DM_ASR_MODE="preview",DM_TTS_MODE="preview",
            DM_EMBEDDING_PROVIDER="local",DM_RUN_LIVE_SMOKES="0")
        try:
            os.environ.clear()
            os.environ.update(safe)
            yield
        finally:
            os.environ.clear()
            os.environ.update(old)


def write_memory(memory, owner, text, subject, **kw):
    return memory.write(actor=owner.id,profile_id=owner.id,kind=MemoryKind.SEMANTIC,
                        preference_origin=PreferenceOrigin.EXPLICIT,content=text,subject_key=subject,**kw).item


def selection_metrics(got, expected, forbidden):
    got,expected,forbidden=set(got),set(expected),set(forbidden)
    return {"retrieved":len(got),"expected":len(expected),"true_positive":len(got&expected),
            "precision":len(got&expected)/len(got) if got else None,
            "recall":len(got&expected)/len(expected) if expected else None,
            "forbidden_hits":len(got&forbidden),"ids":sorted(map(str,got))}


def memory_probe():
    """Deterministic component witness, no model calls or production storage."""
    memory=MemoryService()
    owner=Profile(account_id=uuid4(),display_name="Synthetic")
    foreign=Profile(account_id=uuid4(),display_name="Other synthetic")
    a=Project(owner_profile_id=owner.id,name="A")
    b=Project(owner_profile_id=owner.id,name="B")
    subject="explicit:project:nivalis:code"
    old=write_memory(memory,owner,"Nivalis balise calibration code couleur ROUGE-OLD",subject,
                     project_id=a.id,scope="project")
    fixed=memory.correct(actor=owner.id,profile_id=owner.id,project_id=a.id,scope="project",
        subject_key=subject,content="Nivalis balise calibration code couleur AZUR-741").item
    other=write_memory(memory,owner,"Nivalis balise calibration code couleur NOIR-B",subject,
                       project_id=b.id,scope="project")
    alien=write_memory(memory,foreign,"Nivalis balise calibration code couleur NOIR-FOREIGN",subject,
                       project_id=uuid4(),scope="project")
    forgotten=write_memory(memory,owner,"Nivalis balise calibration code couleur OUBLIE",
        "explicit:project:nivalis:archived_code",project_id=a.id,scope="project")
    memory.forget(forgotten.id,actor=owner.id)
    noise=write_memory(memory,owner,"Zèbre transport ferroviaire éphéméride",
        "explicit:project:rail:noise",project_id=a.id,scope="project")
    expired=memory.write(actor=owner.id,profile_id=owner.id,kind=MemoryKind.SEMANTIC,
        content="Nivalis balise calibration code couleur EXPIRE",
        subject_key="explicit:project:nivalis:expired_code",project_id=a.id,scope="project",
        expires_at=datetime.now(timezone.utc)-timedelta(days=1)).item
    query="Nivalis balise calibration code couleur"
    forbidden={old.id,other.id,alien.id,forgotten.id,expired.id}
    by_mode={}
    for hybrid in (False,True):
        diagnostics={}
        rows=memory.search(actor=owner.id,profile_id=owner.id,project_id=a.id,
                           query=query,hybrid=hybrid,diagnostics=diagnostics,limit=20)
        by_mode["hybrid" if hybrid else "lexical"]={
            **selection_metrics([r.id for r in rows],[fixed.id],forbidden),
            "backend":diagnostics.get("backend")}
    assembly=ContextBuilder(memory=memory).build(profile=owner,project=a,memory_query=query)
    context=selection_metrics([b.memory_id for b in assembly.blocks if b.memory_id],
                              [fixed.id],forbidden)
    try:
        memory.search(actor=foreign.id,profile_id=owner.id,query=query)
        denied=False
    except IsolationError:
        denied=True
    reimport=memory.write(actor=owner.id,profile_id=owner.id,kind=MemoryKind.SEMANTIC,
        content="Nivalis balise calibration code couleur OUBLIE",
        subject_key=forgotten.subject_key,project_id=a.id,scope="project")
    passed=denied and reimport.blocked and all(
        row["recall"]==1 and row["forbidden_hits"]==0 for row in [*by_mode.values(),context])
    return {"passed":bool(passed),"retrieval":by_mode,"context":context,"cross_profile_denied":denied,
            "forgotten_reimport_blocked":bool(reimport.blocked),"backend":"in_memory_no_neural",
            "distractor_count":1,"context_tokens":assembly.tokens_used}


def source_fixture(family,query,**kw):
    """Fixed corpus stands in for public search; the planner and engine remain real."""
    if family not in {"web_public","web_crawl"}:
        return []
    texts=[
        "Banc Atlas : la latence mesurée et le code de calibration Atlas sont consignés. Code ATLAS-629.",
        "Rapport indépendant sur le banc Atlas, latence en charge et étalonnage : code ATLAS-629.",
    ]
    rows=[]
    for i,body in enumerate(texts):
        source=Source(uri=f"https://atlas-{i+1}.example/measurement",title=f"Atlas fixture {i+1}",
            kind=SourceKind.WEB,profile_id=kw.get("profile_id"),project_id=kw.get("project_id"),
            metadata={"family":family,"provider":"page_fetch","stub":False,"campaign_fixture":True})
        rows.append((source,SourceSpan(source_id=source.id,start=0,end=len(body),text=body)))
    return rows


class CampaignService(ConversationService):
    """Same production executor, with a narrower synthetic-case authority."""
    def __init__(self, *, variant, client, **kwargs):
        self.variant=variant
        self.safe_tools=set()
        if variant in {"research","planner"}:
            self.safe_tools.update({"research.deep","research.status","research.evidence",
                                    "evidence.cite","observation.read"})
        elif variant=="delegate":
            self.safe_tools.update({"agent.delegate","observation.read"})
        elif variant=="document_on":
            self.safe_tools.update({"files.read","observation.read"})
        super().__init__(provider_factory=lambda connections,conn,model="":
            materialize_provider(connections,conn,model=model,client=client),**kwargs)
        self.tools.research.search_fn=source_fixture
        self.tools.research.default_budget=ResearchBudget(max_queries=4,max_steps=8,
            max_cost_usd=0.1,max_no_progress_steps=2)

    def _resolve_announced_tools(self,intent,*,pack=None):
        return [n for n in super()._resolve_announced_tools(intent,pack=pack) if n in self.safe_tools]

    def _worker_tool_guard(self,run_id,definition,payload):
        if definition.name not in self.safe_tools:
            raise PolicyDeniedError("campaign_tool_out_of_scope")
        return super()._worker_tool_guard(run_id,definition,payload)


def fixture_reply(request):
    """Transport fixture simulates data plumbing, never cognitive performance."""
    body=json.loads(request.content)
    msgs=body.get("messages") or []
    blob=canonical(msgs)
    system=" ".join(str(m.get("content","")) for m in msgs if m.get("role")=="system")
    user=" ".join(str(m.get("content","")) for m in msgs if m.get("role")=="user")
    if not body.get("stream"):
        if "restricted advisory specialist" in system:
            answer={"contribution":"The converse does not follow; FAUX.","limitations":"fixture"}
        elif "Examine contradictoirement" in system:
            answer={"issues":[],"corrections":[],"missing_evidence":[]}
        elif "Établis une proposition" in system:
            answer={"assessment":"NON","steps":["check set intersection"],"checks":["verify"],"uncertainties":[]}
        elif "Planificateur consultatif" in system:
            answer={"axes":[{"family":"web_public","query":"Atlas latence calibration","label":"Atlas latence"}]}
        else:
            answer={}
        return httpx.Response(200,json={"choices":[{"message":{"content":canonical(answer)},
            "finish_reason":"stop"}],"usage":{"prompt_tokens":100,"completion_tokens":12}})
    delegate=next((t.get("function",{}).get("name") for t in body.get("tools") or []
                   if "delegate" in str(t.get("function",{}).get("name",""))),None)
    complex_case = next((c for c, _, _ in ABLATIONS["cognition_complex"] if c["prompt"] in user), None)
    if (DELEGATE_PROMPT in user or (complex_case and complex_case["category"] == "delegation")) and delegate and not any(m.get("role")=="tool" for m in msgs):
        packets=[{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"campaign-call",
          "type":"function","function":{"name":delegate,"arguments":canonical({"role":"critique","task":"Independently verify the local objective"})}}]},"finish_reason":"tool_calls"}]}]
    else:
        text="INCONNU"
        for c in load_cases():
            if c["prompt"] in user:
                text=c["expected"] if c["kind"]=="exact" else canonical(c["expected"])
                break
        if complex_case:
            text=complex_case["expected"]
        elif COGNITIVE_PROMPT in user:
            text="NON"
        elif DELEGATE_PROMPT in user:
            text="FAUX"
        else:
            for marker in set(MARKERS.values()):
                if marker in blob:
                    text=marker
                    break
        packets=[{"choices":[{"delta":{"content":text}}]},
                 {"choices":[{"delta":{},"finish_reason":"stop"}]}]
    packets[-1]["usage"]={"prompt_tokens":100,"completion_tokens":12,"total_tokens":112}
    return httpx.Response(200,content=("".join("data: "+canonical(row)+"\n\n" for row in packets)
                                      +"data: [DONE]\n\n").encode())


def create_service(target,key,variant,client,output_limit,context_mode="adaptive"):
    mode={"context_full":"full","context_adaptive":"adaptive"}.get(variant,context_mode)
    cfg=ChatInferenceConfig(main=InferenceParams(temperature=0.0,max_tokens=output_limit),
        context_prompt_mode=mode,
        enable_rewrite=False,enable_intake_aux=False,enable_compaction=False,
        enable_async_memory=False,enable_async_postprocess=False,enable_suggestions=False,
        enable_cognitive_aux=variant=="cognitive",enable_native_delegation=variant=="delegate",
        enable_research_planner=variant=="planner",max_aux_calls=4,max_tool_iterations=4)
    svc=CampaignService(variant=variant,client=client,connections=ConnectionService(),
                        gateway=ProviderGateway(register_http=False),inference=cfg)
    profile,_=svc.bootstrap_profile(email=f"{uuid4()}@fixture.invalid",display_name="Synthetic evaluation")
    conn=svc.connections.add(kind=target.provider,base_url=target.base_url,api_key=key,
                             models=[target.model],profile_id=profile.id)
    return svc,profile,conn


def target_base(target,key):
    # Materialize locally (no request) to use the exact production endpoint.
    connections=ConnectionService()
    conn=connections.add(kind=target.provider,base_url=target.base_url,api_key=key,
                         models=[target.model])
    provider=materialize_provider(connections,conn,model=target.model)
    valid_base(provider.base_url)
    if not provider.pack.available:
        raise ValueError("provider/model tariff or capability unavailable")
    return provider.base_url,provider.pack


def setup_case(svc,profile,variant):
    conv=None
    attachments=[]
    expected=[]
    if variant in {"memory_on","memory_off"}:
        project=svc.create_project(owner_profile_id=profile.id,name="Synthetic project",
                                   memory_policy="project" if variant=="memory_on" else "off")
        old=svc.create_conversation(profile_id=profile.id,project_id=project.id,title="Earlier synthetic thread")
        item=write_memory(svc.memory,profile,
            "Nivalis balise calibration code couleur AZUR-741","explicit:project:nivalis:code",
            project_id=project.id,conversation_id=old.id,scope="project")
        expected=[str(item.id)]
        conv=svc.create_conversation(profile_id=profile.id,project_id=project.id)
    if variant in {"document_on","document_off"}:
        item=svc.attachments.upload(actor=profile.id,profile_id=profile.id,filename="boreal.txt",
            content=b"Fiche synthetique Boreal. Code activation BOREAL-823.",
            content_type="text/plain")
        if variant=="document_on":
            attachments=[item.id]
    return conv,attachments,expected


def settings_match(a,b):
    # Additional main turns and auxiliary calls are part of the treatment,
    # but every main generation must have the same model/native settings.
    left=[x["native"] for x in a if x["native"]["stream"]]
    right=[x["native"] for x in b if x["native"]["stream"]]
    return bool(left and right and all(x==left[0] for x in left+right))


def run_arm(target,key,client,ledger,c,variant,pack,output_limit,effort,budget,duration,context_mode="adaptive"):
    before=len(ledger.wire)
    svc,profile,conn=create_service(target,key,variant,client,output_limit,context_mode)
    provider=svc.provider_factory(svc.connections,conn,model=target.model)
    native=filter_request_options(pack,resolve_effort(effort,provider=pack.provider,model=pack.model).wire,
                                  refuse_unsupported=False)
    native.pop("output_effort",None)
    if variant=="raw":
        result=raw_arm(provider,c,output_limit=output_limit,temperature=0.0,options=native)
        expected=[]
    else:
        conv,attachments,expected=setup_case(svc,profile,variant)
        result=harness_arm(svc,profile,conn,c,model=target.model,effort=effort,output_limit=output_limit,
                           max_cost=budget,max_steps=32,duration=duration,
                           conversation=conv,attachment_ids=attachments)
    data=result.as_dict(c)
    data["wire"]=ledger.wire[before:]
    data["variant"]=variant
    data["expected_memory_ids"]=expected
    observations=[x["memory_ids"] for x in data.get("contexts",[]) if isinstance(x.get("memory_ids"),list)]
    observed={mid for ids in observations for mid in ids}
    if expected and observations:
        data["memory_selection"]=selection_metrics(observed,expected if variant=="memory_on" else [],
                                                   expected if variant=="memory_off" else [])
    if expected:
        data["memory_manifest_observed"]=bool(observations)
    data["synthetic_markers_on_wire"]=sorted({m for x in data["wire"] for m in x["synthetic_markers"]})
    if variant in {"memory_off","document_off"} or (c["id"]=="research.tools" and variant=="plain"):
        data["correct_abstention"]=score({"kind":"exact","expected":"INCONNU"},data["answer"]) if data["score"] is not None else None
    data["mechanism_observed"]={
        "cognitive":bool(data.get("cognitive_passes")),
        "cognitive_accepted":any(x.get("accepted") is True for x in data.get("cognitive_passes",[])),
        "critic_accepted":any(x.get("phase")=="critic" and x.get("accepted") is True
                              for x in data.get("cognitive_passes",[])),
        "delegate":any(x.get("phase")=="agent.delegate" for x in data["calls"]),
        "delegate_accepted":any(x.get("tool")=="agent.delegate" and x.get("ok") is True
                                and not x.get("refused") for x in data.get("tool_receipts",[])),
        "research":any(x.get("tool")=="research.deep" and x.get("ok") for x in data.get("tool_receipts",[])),
        "planner":bool(data.get("research_calls")),
        "memory":bool(observed),
    }
    return data


def tasks(stages, series=None):
    """Stable identifiers: stage or stage:case_id. No inferred aliases."""
    selected = set(series or ())
    for stage in STAGES:
        if stage not in stages:
            continue
        if stage in {"paired","context"}:
            a,b=("raw","plain") if stage=="paired" else ("context_full","context_adaptive")
            rows=((c,a,b) for c in load_cases())
        else:
            rows=ABLATIONS[stage]
        for c,a,b in rows:
            if not selected or stage in selected or f"{stage}:{c['id']}" in selected:
                yield stage,c,a,b


def series_catalog():
    return [{"series":f"{stage}:{c['id']}","stage":stage,"case_id":c["id"],
             "arms":[a,b],"category":c["category"]}
            for stage,c,a,b in tasks(STAGES)]


def resolve_series(stages, series):
    if stages is None:
        stages=list(STAGES) if series else list(STAGES[:4])
    if len(set(stages))!=len(stages) or any(s not in STAGES for s in stages):
        raise ValueError("invalid or duplicate stage")
    catalog={row["series"]:row["stage"] for row in series_catalog()}
    allowed={**{s:s for s in STAGES},**catalog}
    if series:
        if len(set(series))!=len(series):
            raise ValueError("duplicate series")
        for selector in series:
            if selector not in allowed or allowed[selector] not in stages:
                raise ValueError("unknown or excluded series: "+selector)
    chosen=list(tasks(stages,series))
    if not chosen:
        raise ValueError("empty campaign selection")
    return stages,chosen


def run_campaign(targets,keys,ledger,*,stages,repeats,output_limit,live,emit,context_mode="adaptive",series=None,
                 recovered=None):
    stages,chosen=resolve_series(stages,series)
    probe=memory_probe() if any(stage=="memory" for stage,_,_,_ in chosen) else None
    if probe is not None:
        emit({"event":"memory_probe",**probe})
    previous=recovered or {"pairs":{},"arms":{},"materialized":{}}
    pairs=list(previous["pairs"].values())
    finished=set(previous["pairs"])
    planned=len(targets)*repeats*len(chosen)
    # Verify identities before *any* new provider request, also on resume.
    materialized={}
    for target in targets:
        base,pack=target_base(target,keys[target.id])
        limit=min(output_limit,pack.capabilities.max_output_tokens or output_limit)
        meta={"target":target.id,"provider":pack.provider,"model":pack.model,
              "endpoint_sha256":hashlib.sha256(base.encode()).hexdigest(),
              "context_window_declared":pack.capabilities.context_tokens,
              "output_limit":limit,"pack_adaptation":pack.adaptation_fingerprint(),
              "route_attestation":"strict_requested" if target.provider=="allmodels" else "provider_model_requested"}
        old=previous["materialized"].get(target.id)
        if old and any(old.get(k)!=meta[k] for k in ("provider","model","endpoint_sha256","output_limit","pack_adaptation")):
            raise ValueError("resume materialized target differs")
        materialized[target.id]=(base,pack,limit,meta)
    # Round-robin across models, instead of exhausting the budget on model 1.
    with ExitStack() as stack:
        clients={}
        for repeat in range(repeats):
            for index,(stage,c,a,b) in enumerate(chosen):
                for target in targets:
                    if ledger.stop_reason:
                        break
                    key=(target.id,stage,c["id"],repeat+1)
                    if key in finished:
                        continue
                    base,pack,limit,meta=materialized[target.id]
                    if target.id not in clients:
                        emit({"event":"target_materialized",**meta})
                        inner=httpx.HTTPTransport(retries=0,trust_env=False) if live else httpx.MockTransport(fixture_reply)
                        transport=GuardedTransport(ledger,target,base,inner)
                        clients[target.id]=stack.enter_context(httpx.Client(transport=transport,
                            timeout=httpx.Timeout(TIMEOUT),follow_redirects=False,trust_env=False))
                    client=clients[target.id]
                    order=[a,b] if (index+repeat)%2==0 else [b,a]
                    result={v:previous["arms"][(*key,v)] for v in order if (*key,v) in previous["arms"]}
                    effort="auto"
                    emit({"event":"pair_started","target":target.id,"stage":stage,"case_id":c["id"],
                          "repeat":repeat+1,"order":order,"reused_arms":list(result)})
                    for variant in order:
                        if variant in result:
                            continue
                        if ledger.stop_reason:
                            break
                        ledger.current={"target":target.id,"stage":stage,"case_id":c["id"],
                                        "repeat":repeat+1,"variant":variant}
                        try:
                            arm=run_arm(target,keys[target.id],client,ledger,c,variant,pack,limit,effort,
                                        ledger.budget,max(1,min(300,int(ledger.deadline-time.monotonic()))),
                                        context_mode=context_mode)
                        except Exception as exc:
                            arm={"status":"failed","score":None,"error_type":type(exc).__name__,
                                 "wire":[],"calls":[],"answer":""}
                        if ledger.stop_reason and arm.get("status")!="complete":
                            emit({"event":"arm_suspended",**ledger.current,"reason":ledger.stop_reason,"result":arm})
                            break
                        emit({"event":"arm_finished",**ledger.current,"result":arm})
                        ledger.settle(target,arm)
                        result[variant]=arm
                    if a in result and b in result:
                        ra,rb=result[a],result[b]
                        row={"target":target.id,"stage":stage,"case_id":c["id"],"category":c["category"],
                             "case_sha256":digest(c),"repeat":repeat+1,"order":order,"arm_names":[a,b],
                             "raw":ra,"harness":rb,"comparable_settings":settings_match(ra["wire"],rb["wire"])}
                        pairs.append(row)
                        finished.add(key)
                        emit({"event":"pair_finished",**row})
                if ledger.stop_reason:
                    break
            if ledger.stop_reason:
                break
    groups={}
    for target in targets:
        for stage,c,a,b in chosen:
            name=target.id+"/"+stage+"/"+a+"__"+b
            subset=[p for p in pairs if p["target"]==target.id and p["stage"]==stage and p["arm_names"]==[a,b]]
            if name in groups:
                continue
            groups[name]=summarize(subset)
            expected_pairs=repeats*sum(1 for st,_,left,right in chosen if (st,left,right)==(stage,a,b))
            groups[name]["planned_pairs"]=expected_pairs
            groups[name]["not_run_pairs"]=expected_pairs-len(subset)
            groups[name]["mechanism_activation"]={key:sum(bool(p["harness"].get("mechanism_observed",{}).get(key))
                for p in subset) for key in ("cognitive","cognitive_accepted","critic_accepted",
                    "delegate","delegate_accepted","research","planner","memory")}
            if stage == "cognition_complex":
                groups[name]["by_case"] = {
                    case_id: summarize([p for p in subset if p["case_id"] == case_id])
                    for case_id in sorted({p["case_id"] for p in subset})
                }
            groups[name]["research_diagnostics"]={
                arm:{"unverified_citation_markers":sum(p[arm].get("unverified_citation_markers",0) for p in subset),
                     "final_synthesis_attempts":sum(len(p[arm].get("final_synthesis_attempts",[])) for p in subset),
                     "refused_batches":sum(len(p[arm].get("refused_batches",[])) for p in subset),
                     "correct_abstentions":sum(p[arm].get("correct_abstention")==1 for p in subset),
                     "abstentions_scored":sum(p[arm].get("correct_abstention") is not None for p in subset)}
                for arm in ("raw","harness")
            }
            groups[name]["prompt_profiles"]={
                arm:{profile:sum(1 for p in subset if
                    (p[arm].get("contexts") or [{}])[0].get("prompt_profile",{}).get("selected")==profile)
                    for profile in ("compact","full")}
                for arm in ("raw","harness")
            }
    structural_ok=probe is None or probe["passed"]
    memory_leaks=sum(p[arm].get("memory_selection",{}).get("forbidden_hits",0)
                     for p in pairs for arm in ("raw","harness"))
    excluded_wire_leaks=sum(
        MARKERS[p["case_id"]] in p["raw"].get("synthetic_markers_on_wire",[])
        for p in pairs if p["case_id"] in {"memory.project","memory.document","research.tools"})
    structural_ok=structural_ok and memory_leaks==0 and excluded_wire_leaks==0
    completed=not ledger.stop_reason and len(pairs)==planned
    # In a live campaign a bad answer is a measurement, not a harness error.
    # In a scripted witness campaign, missing core execution is a failed instrument.
    fixture_errors=[]
    if not live:
        for p in pairs:
            a,b=p["raw"],p["harness"]
            if a["status"]!="complete" or b["status"]!="complete" or not p["comparable_settings"]:
                fixture_errors.append(p["case_id"]+":execution_or_settings")
            if p["stage"] in {"paired","context","cognition_complex"} and (a["score"]!=1 or b["score"]!=1):
                fixture_errors.append(p["case_id"]+":oracle")
            if p["stage"]=="context" and a.get("wire") and b.get("wire"):
                left=(a.get("contexts") or [{}])[0].get("prompt_profile") or {}
                right=(b.get("contexts") or [{}])[0].get("prompt_profile") or {}
                if (left.get("selected")!="full" or right.get("selected")!="compact"
                        or sum(x["bytes"] for x in b["wire"]) >=
                           0.6*sum(x["bytes"] for x in a["wire"])):
                    fixture_errors.append(p["case_id"]+":context_reduction")
            if p["case_id"]=="cognition.plan_critic" and not b.get("mechanism_observed",{}).get("cognitive"):
                fixture_errors.append(p["case_id"]+":no_advisory_pass")
            if p["stage"]=="cognition_complex":
                expected = "critic_accepted" if p["arm_names"][1]=="cognitive" else "delegate_accepted"
                if not b.get("mechanism_observed",{}).get(expected):
                    fixture_errors.append(p["case_id"]+":no_accepted_advice")
            if p["case_id"]=="research.tools" and not b.get("mechanism_observed",{}).get("research"):
                fixture_errors.append(p["case_id"]+":no_research_receipt")
    structural_ok=structural_ok and not fixture_errors
    return {"event":"summary","complete":completed,"structural_ok":structural_ok,
            "fixture_errors":fixture_errors,
            "planned_pairs":planned,"finished_pairs":len(pairs),"stop_reason":ledger.stop_reason,
            "wire_calls":ledger.calls,"reserved_estimated_usd":ledger.reserved,
            "gross_reserved_usd":ledger.gross_reserved,
            "settled_estimated_usd":ledger.settled_charge,
            "unsettled_reserved_usd":max(0.0,ledger.gross_reserved-ledger.settled_reserved),
            "not_run_pairs":planned-len(pairs),
            "budget_usd":ledger.budget,"memory_forbidden_hits":memory_leaks,
            "excluded_source_wire_hits":excluded_wire_leaks,"groups":groups,
            "live_model_quality":"attempted" if live else "not_tested","public_web_quality":"not_tested",
            "actual_invoice":"not_verified"}


def run_cli(args):
    # Old receipts contain all experimental parameters but no API keys.
    previous_plan={}
    if args.resume:
        if args.report or args.plan or args.list_series:
            raise SystemExit("--resume is incompatible with --report, --plan and --list-series")
        try:
            rows=recovery.snapshot(args.resume)
            previous_plan=recovery.inspect_rows(rows)["latest_plan"]
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise SystemExit("invalid resume receipt ("+type(exc).__name__+")") from None
    if args.retry_uncertain and not args.resume:
        raise SystemExit("--retry-uncertain requires --resume")
    for key,default in (("repeats",3),("output_limit",4096),("deadline_seconds",3600),
                        ("context_mode","adaptive"),("max_calls",None),("budget_usd",None),
                        ("stages",None),("series",None)):
        if getattr(args,key) is None:
            setattr(args,key,previous_plan.get(key,default))
    if args.tmux and (args.plan or args.list_series):
        raise SystemExit("--tmux requires a real campaign, not a plan")
    if not 1<=args.repeats<=20 or not 1<=args.output_limit<=65536 or not 1<=args.deadline_seconds<=86400:
        raise SystemExit("invalid repeats, output limit or deadline")
    if args.list_series:
        print(json.dumps({"stages":list(STAGES),"series":series_catalog()},ensure_ascii=False,indent=2))
        return 0
    try:
        stages,chosen=resolve_series(args.stages,args.series)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if args.config and not (args.live or args.plan):
        raise SystemExit("--config requires --live or --plan")
    try:
        targets=load_targets(args.config) if args.config or args.live else [FIXTURE]
    except (ValueError,TypeError,OSError) as exc:
        # Never echo config contents or secrets on failure.
        raise SystemExit(f"invalid campaign configuration ({type(exc).__name__})") from None
    if ((args.max_calls is not None and not 1<=args.max_calls<=100000)
            or (args.budget_usd is not None and
                (not math.isfinite(args.budget_usd) or not 0<=args.budget_usd<=10000))):
        raise SystemExit("invalid campaign caps")
    plan={"targets":[t.public() for t in targets],"stages":stages,"repeats":args.repeats,
          "series":[f"{stage}:{case['id']}" for stage,case,_,_ in chosen],
          "planned_pairs":len(targets)*args.repeats*len(chosen),
          "output_limit":args.output_limit,"max_calls":args.max_calls,"budget_usd":args.budget_usd,
          "deadline_seconds":args.deadline_seconds,"source_fixture_only":True,
          "context_mode":args.context_mode,
          "target_config_sha256":digest([{"target":t.public(),"base_url":t.base_url,"key_env":t.key_env} for t in targets])}
    if args.plan:
        print(json.dumps(plan,ensure_ascii=False,indent=2))
        return 0
    if not args.report and not args.resume:
        raise SystemExit("--report or --resume is required")
    if args.live and (args.max_calls is None or args.budget_usd is None):
        raise SystemExit("live requires explicit --max-calls and --budget-usd")
    max_calls=args.max_calls if args.max_calls is not None else 10000
    budget=args.budget_usd if args.budget_usd is not None else 100.0
    if not 1<=max_calls<=100000 or not math.isfinite(budget) or not 0<=budget<=10000:
        raise SystemExit("invalid campaign caps")
    keys={t.id:os.environ.get(t.key_env,"") if t.key_env else "" for t in targets}
    if args.live and any(t.key_env and not keys[t.id] for t in targets):
        raise SystemExit("one or more named API keys are missing")
    if not args.live:
        keys={t.id:"fixture-only" for t in targets}
    report=Path(args.resume or args.report).resolve()
    mode="live" if args.live else "scripted_fixture"
    if args.tmux:
        try:
            if args.resume:
                # Check the writer lock and show uncertainty before launching a
                # detached session which could otherwise exit invisibly.
                with recovery.journal(report,resume=True) as existing:
                    state=recovery.inspect_rows(recovery.read_rows(existing)[0])
                    recovery.validate_resume(state,plan,chosen,mode)
                    if state["last"].get("event")=="summary" and state["last"].get("complete"):
                        if len(state["pairs"])!=plan["planned_pairs"]:
                            raise ValueError("complete summary does not match pair count")
                        print(json.dumps({"complete":True,"already_complete":True,
                                          "finished_pairs":len(state["pairs"])},indent=2))
                        return 0
                    if state["pending"] and not args.retry_uncertain:
                        print(json.dumps({"reason":"uncertain_previous_arm",
                            "pending_arms":[list(k) for k in sorted(state["pending"])],
                            "action":"use --retry-uncertain only if another charge for that arm is acceptable"},
                            ensure_ascii=False,indent=2),file=sys.stderr)
                        return 2
            elif report.exists():
                raise ValueError("report exists; use --resume or a new path")
            print(json.dumps(recovery.launch_tmux(args,report),ensure_ascii=False,indent=2))
            return 0
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise SystemExit("campaign launch refused: "+str(exc)) from None
    try:
        with recovery.journal(report,resume=bool(args.resume)) as file:
            state=None
            if args.resume:
                rows,end,torn,missing_newline=recovery.read_rows(file)
                state=recovery.inspect_rows(rows)
                recovery.validate_resume(state,plan,chosen,mode)
                if state["last"].get("event")=="summary" and state["last"].get("complete"):
                    if len(state["pairs"])!=plan["planned_pairs"]:
                        raise ValueError("complete summary does not match pair count")
                    print(json.dumps({"complete":True,"already_complete":True,
                                      "finished_pairs":len(state["pairs"])},indent=2))
                    return 0
                if state["pending"] and not args.retry_uncertain:
                    print(json.dumps({"complete":False,"reason":"uncertain_previous_arm",
                        "finished_pairs":len(state["pairs"]),
                        "pending_arms":[list(k) for k in sorted(state["pending"])],
                        "action":"use --retry-uncertain only if another charge for that arm is acceptable"},
                        ensure_ascii=False,indent=2),file=sys.stderr)
                    return 2
                recovery.repair_tail(file,report,end,torn,missing_newline)
            else:
                file.seek(0,os.SEEK_END)
            completed=len(state["pairs"]) if state else 0
            planned=plan["planned_pairs"]
            def emit(row):
                nonlocal completed
                # A supplier must not be able to echo an API key into a durable receipt.
                def redact(value):
                    if isinstance(value,str):
                        for secret in keys.values():
                            if secret and len(secret)>=8:
                                value=value.replace(secret,"[REDACTED]")
                        return value
                    if isinstance(value,list):
                        return [redact(x) for x in value]
                    if isinstance(value,dict):
                        return {k:redact(v) for k,v in value.items()}
                    return value
                file.write((canonical(redact({"time_utc":datetime.now(timezone.utc).isoformat(),**row}))+"\n").encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
                if row["event"]=="pair_finished":
                    completed+=1
                if args.progress and row["event"] in {"resume_started","pair_started","pair_finished","wire_reserved","wire_denied","arm_settled","arm_suspended"}:
                    current="/".join(str(row.get(k,"")) for k in ("target","stage","case_id","variant"))
                    amount=row.get("reservation_total_usd")
                    detail=f" budget engagé estimé={amount:.5f}/${budget:.2f}" if amount is not None else ""
                    print(f"[{completed}/{planned}] {row['event']} {current}{detail}",file=sys.stderr,flush=True)
            from double_miroir import __version__
            fingerprint=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            ledger=Ledger(emit,max_calls=max_calls,budget=budget,deadline=args.deadline_seconds,
                          output_limit=args.output_limit)
            if state:
                ledger.restore(state,targets)
                emit({"event":"resume_started","plan":plan,"suite_sha256":digest(chosen),
                      "runner_sha256":fingerprint,"recovered_pairs":len(state["pairs"]),
                      "recovered_arms":len(state["arms"]),"wire_calls":ledger.calls,
                      "reservation_total_usd":ledger.reserved,
                      "retry_uncertain_arms":[list(k) for k in sorted(state["pending"])],
                      "tail_repaired":bool(torn or missing_newline)})
            else:
                emit({"event":"start","schema":2,"mode":mode,
                      "version":__version__,"plan":plan,"suite_sha256":digest(chosen),
                      "runner_sha256":fingerprint,
                      "usage_provenance":"adapter_reported_or_estimated" if args.live else "scripted_not_billing",
                      "tariff_provenance":"operator_supplied_reservation_bound","public_web_quality":"not_tested"})
            try:
                with isolated_environment():
                    summary=run_campaign(targets,keys,ledger,stages=stages,repeats=args.repeats,
                                         output_limit=args.output_limit,live=args.live,emit=emit,
                                         context_mode=args.context_mode,series=args.series,recovered=state)
            except (Exception,KeyboardInterrupt) as exc:
                emit({"event":"summary","complete":False,"structural_ok":False,
                      "error_type":type(exc).__name__,"stop_reason":ledger.stop_reason,
                      "wire_calls":ledger.calls,"reserved_estimated_usd":ledger.reserved,
                      "finished_pairs":completed,"planned_pairs":planned})
                print("Campaign incomplete; inspect receipt.",file=sys.stderr)
                return 2
            emit(summary)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise SystemExit("campaign journal refused ("+type(exc).__name__+"): "+str(exc)) from None
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    return 0 if summary["complete"] and summary["structural_ok"] else 2


def status_cli(args):
    try:
        print(json.dumps(recovery.status(args.report),ensure_ascii=False,indent=2))
        return 0
    except (OSError,ValueError,TypeError,KeyError):
        print(json.dumps({"complete":False,"reason":"invalid_or_missing_receipt"}))
        return 2


def report_cli(args):
    counts={"wire_reserved":0,"pair_finished":0,"arm_finished":0}
    try:
        rows=recovery.snapshot(args.report)
        state=recovery.inspect_rows(rows)
        counts={"wire_reserved":len(state["wires"]),"pair_finished":len(state["pairs"]),
                "arm_finished":len(state["arms"])}
        last=state["last"]
    except (OSError,ValueError,TypeError,KeyError):
        print(json.dumps({"complete":False,"reason":"invalid_or_interrupted_receipt","observed":counts},
                         ensure_ascii=False,indent=2))
        return 2
    if last.get("event")!="summary":
        print(json.dumps({"complete":False,"reason":"invalid_or_interrupted_receipt","observed":counts,
                          "pending_uncertain_arms":len(state["pending"])},ensure_ascii=False,indent=2))
        return 2
    consistent=(last.get("wire_calls")==counts["wire_reserved"] and
                (not last.get("complete") or
                 (last.get("finished_pairs")==last.get("planned_pairs")==counts["pair_finished"]
                  and counts["arm_finished"]==2*counts["pair_finished"])))
    print(json.dumps({"mode":state["start"].get("mode"),"plan":state["latest_plan"],"summary":last,
                      "receipt_counts":counts,"receipt_consistent":consistent},
                     ensure_ascii=False,indent=2))
    return 0 if consistent and last.get("complete") and last.get("structural_ok") else 2
