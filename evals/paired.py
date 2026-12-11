"""M-01: paired direct adapter / real chat harness measurement.

The shipped CLI is deliberately fixture-only: no real model quality claim.
The comparator and the oracle are independent of provider-generated scores.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import tempfile
from threading import Thread
import time
from contextlib import contextmanager
from typing import Any

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.connections.service import ConnectionService
from double_miroir.app.connections.materialize import materialize_provider
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.telemetry.call_port import CallPort
from double_miroir.domain.entities import Budget
from double_miroir.domain.states import RunState

ROOT = Path(__file__).resolve().parents[1]
SUITE = Path(__file__).with_name("paired_cases.json")
MODEL = "fixture-paired"
OUTPUT_LIMIT = 256
TEMPERATURE = 0.0
MAX_COST = 0.10
MAX_STEPS = 24


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def load_cases(path=SUITE):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty benchmark suite")
    ids = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"id","category","prompt","kind","expected"}
                or any(not isinstance(row[k], str) or not row[k].strip()
                       for k in ("id","category","prompt"))
                or row["id"] in ids or row["kind"] not in {"exact","json"}
                or (row["kind"] == "exact" and not isinstance(row["expected"], str))):
            raise ValueError("invalid or duplicate case")
        ids.add(row["id"])
    canonical(rows)
    return rows


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def score(case, answer):
    """Objective task contract, not a semantic/LLM judge.

    Only outer whitespace is ignored. JSON objects can reorder keys but
    values/types must match exactly. Duplicate keys, prose, NaN fail.
    """
    if not isinstance(answer, str):
        return 0
    if case["kind"] == "exact":
        return int(answer.strip() == case["expected"])
    try:
        actual = json.loads(answer, object_pairs_hook=unique_object)
        return int(canonical(actual) == canonical(case["expected"]))
    except (ValueError, TypeError, RecursionError):
        return 0


def totals(records):
    """All attempts, including failed ones; never impute missing as free."""
    def number(value):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and value >= 0)
    def metric(key):
        known = [r[key] for r in records if number(r.get(key))]
        return {"known_subtotal": sum(known) if known else None,
                "known_calls": len(known), "unknown_calls": len(records)-len(known),
                "total": sum(known) if records and len(known)==len(records) else None}
    return {"calls": len(records),
            "failed_calls": sum(r.get("ok") is False or r.get("interrupted") is True for r in records),
            **{k:metric(k) for k in ("input_tokens","output_tokens","reflection_tokens",
                                    "cache_read_tokens","cache_write_tokens","cost_usd")},
            "provider_reported_cost_usd": metric("provider_reported_cost_usd"),
            "budget_charge_usd": metric("budget_charge_usd")}


def receipt(record):
    # No raw bodies, endpoints, secrets, prompts or arbitrary exception text.
    return {k:v for k,v in record.items() if k in {
        "provider","model","phase","kind","attempt","ok","interrupted","input_tokens",
        "output_tokens","reflection_tokens","cache_read_tokens","cache_write_tokens",
        "quality","cost_usd","cost_source","provider_reported_cost_usd","reserved_cost_usd",
        "budget_charge_usd","latency_ms","ttft_ms"}}


@dataclass
class Arm:
    status: str
    answer: str
    wall_ms: float
    visible_ttft_ms: float | None
    calls: list[dict]
    detail: dict

    def as_dict(self, case):
        return {"status":self.status,"answer":self.answer,
                "score":score(case,self.answer) if self.status=="complete" else None,
                "wall_ms":self.wall_ms,"visible_ttft_ms":self.visible_ttft_ms,
                "calls":self.calls,"totals":totals(self.calls),**self.detail}


def elapsed(start):
    return round((time.perf_counter()-start)*1000,3)


def raw_arm(provider, case, *, output_limit=OUTPUT_LIMIT, temperature=TEMPERATURE, options=None):
    port=CallPort()
    start=time.perf_counter()
    parts=[]
    ttft=None
    terminal=None
    error=None
    try:
        for chunk, _ in port.stream(provider,[{"role":"user","content":case["prompt"]}],
                phase="main.raw",max_tokens=output_limit,temperature=temperature,options=options):
            if chunk.text and not chunk.internal:
                if ttft is None:
                    ttft=elapsed(start)
                parts.append(chunk.text)
            if chunk.done:
                terminal=chunk.finish_reason
    except Exception as exc:
        error=type(exc).__name__
    records=[receipt(r.to_dict()) for r in port.records()]
    status=("failed" if error else "complete" if terminal=="stop" and records
            and all(r.get("ok") and not r.get("interrupted") for r in records)
            else "incomplete")
    return Arm(status,"".join(parts),elapsed(start),ttft,records,
               {"terminal":terminal,"error_type":error})


def harness_arm(svc, profile, connection, case, *, model=MODEL, effort="auto",
                output_limit=OUTPUT_LIMIT, max_cost=MAX_COST, max_steps=MAX_STEPS,
                duration=60, conversation=None, attachment_ids=None):
    # Fresh conversation, real admission, executor, context and durable-event
    # shape. No direct calls to private synthesis functions.
    conv=conversation or svc.create_conversation(profile_id=profile.id, title="Paired measurement")
    start=time.perf_counter()
    ttft=None
    run=None
    answer=""
    msg=None
    error=None
    try:
        run,_=svc.send_message(actor=profile.id,conversation_id=conv.id,
            content=case["prompt"],provider=connection.kind,model=model,
            connection_id=connection.id,effort=effort,max_output_tokens=output_limit,
            budget=Budget(max_steps=max_steps,max_cost_usd=max_cost,max_duration_seconds=duration),
            start_executor=False,attachment_ids=attachment_ids)
        for event in svc.stream_run(run.id):
            if ttft is None and event.event_type=="message.token" and event.payload.get("text"):
                ttft=elapsed(start)
        run=svc.get_run(run.id)
        messages=svc.list_messages(conv.id,actor=profile.id)
        msg=next((m for m in messages if m.id==run.assistant_message_id),None)
        answer=msg.content if msg is not None else ""
    except Exception as exc:
        error=type(exc).__name__
    events=svc.events_since(run.id) if run is not None else []
    calls=[receipt(e.payload) for e in events if e.event_type=="run.call_record"]
    contexts=[]
    for e in events:
        if e.event_type not in {"run.context_assembled","run.context_rebudget"}:
            continue
        manifest=e.payload.get("manifest",{}) if e.event_type=="run.context_assembled" else e.payload
        gen=manifest.get("generation") or {}
        contexts.append({"seq":e.seq,"kind":e.event_type,
            "call_index":manifest.get("call_index"),"request_hash":e.payload.get("provider_request_hash"),
            "body_chars":manifest.get("body_chars"),"input_estimate":gen.get("input_tokens"),
            "output_limit":gen.get("effective_ceiling",gen.get("output_tokens")),
            "window":gen.get("window"),"measure_quality":gen.get("measure_quality"),
            "prompt_profile":manifest.get("prompt_profile") or {},
            # The journal's initial manifest contains a count, not the
            # full private block list. Rebudget receipts omit memory IDs.
            "memory_ids":[str(mid) for mid in manifest["memory_ids"]]
                          if isinstance(manifest.get("memory_ids"),list) else None,
            "memory_blocks":e.payload.get("memory_hits")})
    terminal=run.state.value if run is not None else None
    status=("failed" if error or terminal=="FAILED" else "complete"
            if run is not None and run.state is RunState.COMPLETE and run.assistant_message_id
            and calls and any(r.get("phase","").startswith("main") and r.get("ok") for r in calls)
            else "incomplete")
    return Arm(status,answer,elapsed(start),ttft,calls,
        {"terminal":terminal,"error_type":error,"contexts":contexts,
         "budget":run.budget.model_dump(mode="json") if run is not None else None,
         "tool_observations":sum(e.event_type=="tool.observation" for e in events),
         "cognitive_passes":[{k:e.payload.get(k) for k in ("phase","accepted","status","error_type")}
                            for e in events if e.event_type=="cognition.pass_finished"],
         "research_calls":sum(1 for e in events if e.event_type=="run.call_record"
                              and str(e.payload.get("phase","")).startswith("research")),
         "citation_count":len(msg.citation_refs or []) if msg is not None else 0,
         "unverified_citation_markers":answer.count("[citation non vérifiée]"),
         "final_synthesis_attempts":[{k:e.payload.get(k) for k in ("reason","call_index")}
                                   for e in events if e.event_type=="tools.final_synthesis"],
         "refused_batches":[{k:e.payload.get(k) for k in ("reason","count","remaining")}
                           for e in events if e.event_type=="tools.batch_refused"],
         "tool_receipts":[{"tool":e.payload.get("tool"),"ok":e.payload.get("ok"),
                           "refused":e.payload.get("refused")} for e in events
                           if e.event_type=="tool.observation"],
         "research_receipts":[{"ok":e.payload.get("ok"),
                 "stop_reason":(e.payload.get("output") or {}).get("stop_reason"),
                 "coverage":(e.payload.get("output") or {}).get("coverage"),
                 "queries":(e.payload.get("output") or {}).get("query_summary")}
             for e in events if e.event_type=="tool.observation"
             and e.payload.get("tool")=="research.deep" and isinstance(e.payload.get("output"),dict)]})


@contextmanager
def fixture_server(cases, *, missing_usage=False):
    """Same local OpenAI-compatible endpoint for both arms. Scripted answers
    and counters, not a model or tokenizer. No arbitrary remote endpoint."""
    captures=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                length=int(self.headers.get("Content-Length","0"))
                if self.path!="/v1/chat/completions" or not 0<length<=2_000_000:
                    self.send_error(400)
                    return
                raw=self.rfile.read(length)
                body=json.loads(raw)
                capture={"model":body.get("model"),"stream":body.get("stream"),
                    "temperature":body.get("temperature"),"max_tokens":body.get("max_tokens"),
                    "bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),
                    "message_count":len(body.get("messages") or []),
                    "tool_count":len(body.get("tools") or []),
                    "system_present":any(m.get("role")=="system" for m in body.get("messages") or [])}
                captures.append(capture)
                # Select by the current user text, not by the benchmark arm.
                user_text="\n".join(str(m.get("content","")) for m in body.get("messages") or [] if m.get("role")=="user")
                matches=[c for c in cases if c["prompt"] in user_text]
                if len(matches)!=1 or body.get("model")!=MODEL or body.get("stream") is not True:
                    self.send_error(422)
                    return
                c=matches[0]
                reply=c["expected"] if c["kind"]=="exact" else canonical(c["expected"])
                packets=[{"choices":[{"delta":{"content":reply}}]},
                         {"choices":[{"delta":{},"finish_reason":"stop"}]}]
                if not missing_usage:
                    packets[-1]["usage"]={"prompt_tokens":100,"completion_tokens":12,"total_tokens":112}
                data=("".join("data: "+canonical(p)+"\n\n" for p in packets)+"data: [DONE]\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ValueError, TypeError, KeyError):
                self.send_error(400)
        def log_message(self,*args):
            pass
    server=HTTPServer(("127.0.0.1",0),Handler)
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1",captures
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def comparable(raw, harness):
    """Observed native settings, not just requested settings. Tools and system
    context are intentionally the intervention; no claim of equal total budget."""
    if len(raw)!=1 or len(harness)!=1:
        return False
    a,b=raw[0],harness[0]
    return (a["model"]==b["model"]==MODEL and a["stream"] is True and b["stream"] is True
            and a["max_tokens"]==b["max_tokens"]==OUTPUT_LIMIT
            and a["temperature"]==b["temperature"]==TEMPERATURE)


def run_fixture(cases, *, missing_usage=False):
    pairs=[]
    with fixture_server(cases,missing_usage=missing_usage) as (endpoint,captures):
        for index,case in enumerate(cases):
            # Fresh service/profile per case, no cross-case memory or DB.
            svc=ConversationService(gateway=ProviderGateway(register_http=False),
                connections=ConnectionService(),
                inference=ChatInferenceConfig(main=InferenceParams(temperature=TEMPERATURE,max_tokens=OUTPUT_LIMIT),
                    enable_rewrite=False,enable_intake_aux=False,enable_compaction=False,
                    enable_async_memory=False,enable_async_postprocess=False,enable_suggestions=False,
                    enable_cognitive_aux=False,enable_native_delegation=False,enable_research_planner=False,
                    max_aux_calls=0))
            profile,_=svc.bootstrap_profile(email=f"paired-{index}@fixture.invalid",display_name="Fixture")
            conn=svc.connections.add(kind="openai-compatible",base_url=endpoint,
                    api_key="fixture-only",models=[MODEL],profile_id=profile.id)
            provider=materialize_provider(svc.connections,conn,model=MODEL)
            order=["raw","harness"] if index%2==0 else ["harness","raw"]
            results={}
            for arm in order:
                before=len(captures)
                result=raw_arm(provider,case) if arm=="raw" else harness_arm(svc,profile,conn,case)
                results[arm]={**result.as_dict(case),"wire":captures[before:]}
            pairs.append({"case_id":case["id"],"category":case["category"],
                "case_sha256":digest(case),"order":order,**results,
                "comparable_settings":comparable(results["raw"]["wire"],results["harness"]["wire"])})
    return pairs


def summarize(pairs):
    counts={"pairs":len(pairs),"eligible_pairs":0,"ineligible_pairs":0,
            "raw_wins":0,"harness_wins":0,"ties":0,"raw_passes":0,"harness_passes":0}
    metrics = {key: [] for key in ("wall_ms","visible_ttft_ms","input_tokens","output_tokens",
                                   "cost_usd","body_bytes","calls")}
    categories={}
    for p in pairs:
        a,b=p["raw"],p["harness"]
        if not p["comparable_settings"] or a["score"] is None or b["score"] is None:
            counts["ineligible_pairs"]+=1
            continue
        counts["eligible_pairs"]+=1
        counts["raw_passes"]+=a["score"]
        counts["harness_passes"]+=b["score"]
        counts["raw_wins"]+=a["score"]>b["score"]
        counts["harness_wins"]+=b["score"]>a["score"]
        counts["ties"]+=a["score"]==b["score"]
        category=categories.setdefault(p.get("category","unspecified"),{"pairs":0,"raw_passes":0,"harness_passes":0})
        category["pairs"]+=1
        category["raw_passes"]+=a["score"]
        category["harness_passes"]+=b["score"]
        def add(key,x,y):
            if all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in (x,y)):
                metrics[key].append((x,y))
        for key in ("wall_ms","visible_ttft_ms"):
            add(key,a.get(key),b.get(key))
        for key in ("input_tokens","output_tokens","cost_usd"):
            add(key,a.get("totals",{}).get(key,{}).get("total"),
                b.get("totals",{}).get(key,{}).get("total"))
        if "wire" in a and "wire" in b:
            add("body_bytes",sum(x["bytes"] for x in a["wire"]),sum(x["bytes"] for x in b["wire"]))
        if "calls" in a and "calls" in b:
            add("calls",len(a["calls"]),len(b["calls"]))
    n=counts["eligible_pairs"]
    counts["paired_score_delta"]=(counts["harness_passes"]-counts["raw_passes"])/n if n else None
    counts["paired_metrics"]={key:{"pairs":len(rows),"unknown_pairs":n-len(rows),
        "raw_mean":sum(a for a,b in rows)/len(rows) if rows else None,
        "harness_mean":sum(b for a,b in rows)/len(rows) if rows else None,
        "mean_delta":sum(b-a for a,b in rows)/len(rows) if rows else None}
        for key,rows in metrics.items()}
    counts["mean_wall_delta_ms"]=counts["paired_metrics"]["wall_ms"]["mean_delta"]
    counts["categories"]=categories
    counts["arm_failures"]={arm:sum(p[arm]["status"]!="complete" for p in pairs)
                            for arm in ("raw","harness")}
    return counts


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,required=True,help="new JSON report path")
    parser.add_argument("--missing-usage",action="store_true",help="exercise unknown-counter reporting")
    args=parser.parse_args(argv)
    # This command is fixture-only. Discard ambient DB and credentials before
    # constructing services, use isolated home/data; no paid or external calls.
    report=args.report.resolve()
    cases=load_cases()
    try:
        revision=subprocess.check_output(["git","-C",str(ROOT),"rev-parse","HEAD"],text=True,timeout=10).strip()
        dirty=bool(subprocess.check_output(["git","-C",str(ROOT),"status","--porcelain"],timeout=10).strip())
    except (OSError,subprocess.SubprocessError):
        revision=None;dirty=None
    from scripts.qualify_local import clean_environment
    with tempfile.TemporaryDirectory(prefix="dm-paired-") as tmp:
        environment=clean_environment(Path(tmp),ROOT)
        environment["DM_RESEARCH_OFFLINE"]="1"
        original=dict(os.environ)
        try:
            os.environ.clear();os.environ.update(environment)
            pairs=run_fixture(cases,missing_usage=args.missing_usage)
        finally:
            os.environ.clear();os.environ.update(original)
    summary=summarize(pairs)
    payload={"schema":1,"mode":"scripted_loopback_fixture","live_quality":"not_tested",
        "usage_provenance":"scripted_fixture_not_provider_billing",
        "revision":revision,"working_tree_dirty":dirty,"suite_sha256":digest(cases),
        "runner_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "created_utc":datetime.now(timezone.utc).isoformat(),"python":platform.python_version(),
        "settings":{"model":MODEL,"output_limit":OUTPUT_LIMIT,"temperature":TEMPERATURE,
            "harness_max_cost_usd":MAX_COST,"harness_max_steps":MAX_STEPS,
            "auxiliaries_enabled":False,"memory_write_enabled":False},
        "pairs":pairs,"summary":summary}
    with report.open("x",encoding="utf-8") as f:
        f.write(json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    print(canonical(summary))
    return int(summary["ineligible_pairs"]>0 or summary["raw_passes"]!=len(pairs)
               or summary["harness_passes"]!=len(pairs))


if __name__=="__main__":
    raise SystemExit(main())
