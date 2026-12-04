"""Deterministic research control. Candidate coverage is not entailment."""
from __future__ import annotations
import hashlib
import re
import unicodedata
from contextvars import ContextVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from double_miroir.domain.entities import CoverageAspect

ENGINE_TRACE: ContextVar[list | None] = ContextVar("research_engine_trace",default=None)
CANCEL_CHECK: ContextVar[object] = ContextVar("research_cancel_check",default=None)

def trace_engine(engine,status):
    trace=ENGINE_TRACE.get()
    if trace is not None:
        trace.append({"engine":engine,"status":status})

def check_cancel():
    check=CANCEL_CHECK.get()
    if callable(check) and check():
        raise InterruptedError("research cancelled")

STOP = set(("avec sans pour dans chez depuis entre quels quelles quel quelle comment pourquoi "
            "faire faites recherche approfondie cherche chercher enquete etude etudes sur les des "
            "une aux par qui que est sont ses ces cette ainsi puis aussi concernant donne "
            "the and for with from what how why which are was were research deep search "
            "find about study studies evidence sources source").split())

def tokens(text):
    norm = "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))
    return set(re.findall(r"[^\W_]{3,}", norm)) - STOP

def aspects_for(question, max_aspects=6):
    clauses = [c.strip(" \n\t:-,") for c in re.split(
        r"[;?\n]+|,\s+(?:et\s+)?(?=\w)|\s+(?:ainsi que|puis|et aussi|and also|versus)\s+",
        question, flags=re.I) if tokens(c)]
    if not clauses:
        clauses = [question.strip() or "question"]
    if len(clauses)==1:
        ordered = [t for t in re.findall(r"[^\W_]{3,}", clauses[0]) if tokens(t)]
        if len(ordered)>=4:
            clauses += list(dict.fromkeys(ordered))[:max_aspects-1]
    result=[]
    for label in clauses:
        label=label[:240]
        if not tokens(label) or any(tokens(a.label)==tokens(label) for a in result):
            continue
        result.append(CoverageAspect(key=f"facet:{len(result)+1}",label=label,required=True))
        if len(result)>=max_aspects:
            break
    return result or [CoverageAspect(key="facet:1",label=question[:240],required=True)]

def matched_aspects(text, aspects):
    words=tokens(text)
    return [a for a in aspects if tokens(a.label) and
            len(words & tokens(a.label)) >= max(min(2,len(tokens(a.label))),(len(tokens(a.label))+1)//2)]

def canonical_url(uri):
    try:
        p=urlsplit(uri)
        if p.scheme not in {"http","https"}:
            return uri.rstrip("/")
        params=[(a,b) for a,b in parse_qsl(p.query,keep_blank_values=True)
                if not a.lower().startswith("utm_") and a.lower() not in {"fbclid","gclid","mc_cid","mc_eid"}]
        host=(p.hostname or "").lower().rstrip(".")
        if p.port and p.port not in {80,443}:
            host += ":"+str(p.port)
        return urlunsplit(("https",host,p.path.rstrip("/") or "/",urlencode(sorted(params)),""))
    except ValueError:
        return uri.rstrip("/")

def publisher_group(uri):
    try:
        host=(urlsplit(uri).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    labels=host.split(".")
    if len(labels)>=3 and labels[-1] in {"uk","au","nz","jp","br","za"} and labels[-2] in {"co","com","org","ac","gov"}:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels)>=2 else host

def content_digest(text):
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()

def duplicate_text(text, previous):
    digest=content_digest(text)
    words=tokens(text)
    for row in previous:
        other=str(row.get("text") or "")
        if digest==content_digest(other):
            return True
        old=tokens(other)
        # Differences in numeric values and negation may be the very conflict
        # we seek. Never collapse such passages as near-duplicates.
        sensitive = lambda value: re.findall(r"\b(?:\d+(?:[.,]\d+)?|not|never|no|pas|jamais|sans|aucun|aucune)\b",value.casefold())
        if (len(words)>=12 and len(old)>=12 and len(words & old)/len(words | old)>=.9
                and sensitive(text)==sensitive(other)):
            return True
    return False

def source_quality(row):
    if row.get("stub") or row.get("family") in {"corpus","web","connector"}:
        return "demo"
    if row.get("provider") in {"page_fetch","web_crawl","wikipedia_summary"}:
        return "page_read"
    return "discovery_only"

def assessment(matrix, sources, contradictions=()):
    by_id={str(r.get("source_id")):r for r in sources}
    conflicts={str(c.source_id_a) for c in contradictions if not c.resolved}
    conflicts.update(str(c.source_id_b) for c in contradictions if not c.resolved)
    facets=[]
    for a in matrix.aspects:
        if not a.required:
            continue
        rows=[by_id[str(c.source_id)] for c in matrix.cells
              if c.aspect_key==a.key and str(c.source_id) in by_id and
              c.status.value in {"covered","partial","contradicted"}]
        unique={str(r["source_id"]):r for r in rows}
        read=[r for r in unique.values() if source_quality(r)=="page_read"]
        groups=sorted({publisher_group(str(r.get("uri") or "")) for r in read}-{""})
        conflict=any(str(r["source_id"]) in conflicts for r in unique.values())
        status=("contested" if conflict else "diverse_candidates" if len(groups)>=2 else
                "single_publisher" if read else "discovery_only" if unique else "uncovered")
        facets.append({"key":a.key,"label":a.label,"status":status,"candidate_count":len(unique),
                       "read_count":len(read),"publisher_groups":groups,
                       "span_ids":[str(r["span_id"]) for r in read][:8]})
    n=max(1,len(facets))
    return {"facets":facets,"candidate_ratio":sum(f["candidate_count"]>0 for f in facets)/n,
            "read_ratio":sum(f["read_count"]>0 for f in facets)/n,
            "diversity_ratio":sum(f["status"]=="diverse_candidates" for f in facets)/n,
            "publisher_groups":sorted({g for f in facets for g in f["publisher_groups"]}),
            "unresolved_conflicts":sum(not c.resolved for c in contradictions),
            "semantic_verification":False,
            "meaning":"Lexical candidate coverage and publisher diversity only; not claim entailment."}

def coverage_ready(report, threshold):
    return bool(report["facets"] and report["read_ratio"]==1.0 and
                report["diversity_ratio"]>=max(.5,threshold) and
                len(report["publisher_groups"])>=2 and not report["unresolved_conflicts"])

def next_step(plan,offset,report):
    if offset>=len(plan) or plan[offset].get("gap")=="full_question":
        return offset
    priority={"uncovered":4,"discovery_only":3,"contested":3,"single_publisher":2,"diverse_candidates":0}
    ranks={f["key"]:priority[f["status"]] for f in report["facets"]}
    return max(range(offset,len(plan)),key=lambda i:(ranks.get(plan[i].get("gap"),1),-i))


def merge_plan(question,families,facets,host_plan,advice):
    """Model proposes bounded query variants; host preserves mandate and controls scope."""
    if not isinstance(advice,dict) or not isinstance(advice.get("axes"),list):
        return host_plan,0
    qwords=tokens(question)
    allowed=set(families) & {"web_public","web_crawl"}
    proposed=[]
    seen={(s["family"]," ".join(s["query"].casefold().split())) for s in host_plan}
    for row in advice["axes"][:8]:
        if not isinstance(row,dict):
            continue
        family=row.get("family")
        query=row.get("query")
        label=row.get("label")
        if (not isinstance(family,str) or family not in allowed or
                not isinstance(query,str) or not isinstance(label,str)):
            continue
        query=" ".join(query.split())
        if not query or len(query)>360 or not (tokens(query)&qwords):
            continue
        if any(s in query.lower() for s in ("http://","https://","file://","localhost","127.0.0.1")):
            continue
        key=(family,query.casefold())
        if key in seen:
            continue
        candidates=[(len(tokens(f.label)&tokens(label+" "+query)),f.key) for f in facets]
        overlap,gap=max(candidates,default=(0,""))
        if overlap==0:
            continue
        seen.add(key)
        proposed.append({"family":family,"query":query,"gap":gap,"stop":"adaptive_gap",
                         "variant":"model_proposal","prompt_meta":{"mode":"bounded_llm","prompt_id":"research.plan"}})
    if not proposed:
        return host_plan,0
    first=[x for x in host_plan if x.get("gap")=="full_question"]
    remaining=[x for x in host_plan if x.get("gap")!="full_question"]
    return (first+proposed+remaining)[:96],len(proposed)
