"""Campaign protocol witnesses; no actual supplier or production DB."""
import json
from types import SimpleNamespace
import httpx
import pytest
from evals.campaign import (FIXTURE, GuardedTransport, Ledger, LimitReached, load_targets,
    memory_probe, run_campaign, isolated_environment, settings_match, fixture_reply)
from double_miroir.cli import build_parser


def test_cli_plan_and_report_commands(tmp_path,capsys):
    parser=build_parser()
    args=parser.parse_args(["evals","campaign","--plan","--repeats","1"])
    assert args.func(args)==0
    plan=json.loads(capsys.readouterr().out)
    assert plan["planned_pairs"]==14 and len(plan["stages"])==4
    path=tmp_path/"interrupted.jsonl"
    path.write_text('{"event":"start"}\n')
    args=parser.parse_args(["evals","report",str(path)])
    assert args.func(args)==2
    assert json.loads(capsys.readouterr().out)["complete"] is False
    path.write_text('{"event":"start"}\n{"event":"summary","complete":true,"structural_ok":true,"wire_calls":1,"planned_pairs":1,"finished_pairs":1}\n')
    assert args.func(args)==2
    assert json.loads(capsys.readouterr().out)["receipt_consistent"] is False


def test_config_refuses_unpinned_allmodels_and_missing_price(tmp_path):
    p=tmp_path/"config.json"
    target={"id":"route","provider":"allmodels","model":"author/model","key_env":"TEST_KEY",
            "input_usd_per_million":1,"output_usd_per_million":2}
    p.write_text(json.dumps({"targets":[target]}))
    with pytest.raises(ValueError):
        load_targets(p)
    target["model"]="author/model@host~1~2"
    p.write_text(json.dumps({"targets":[target]}))
    assert load_targets(p)[0].model==target["model"]


def test_global_guard_reserves_before_request_and_never_redirects():
    emitted=[]
    hits=[]
    ledger=Ledger(emitted.append,max_calls=1,budget=1,deadline=60,output_limit=512)
    def handler(req):
        assert emitted[-1]["event"]=="wire_reserved"
        hits.append(req.url.path)
        return httpx.Response(200,json={"ok":True})
    base=FIXTURE.base_url
    with httpx.Client(transport=GuardedTransport(ledger,FIXTURE,base,httpx.MockTransport(handler))) as c:
        payload={"model":FIXTURE.model,"stream":True,"max_tokens":256,"messages":[]}
        assert c.post(base+"/chat/completions",json=payload).status_code==200
        with pytest.raises(LimitReached):
            c.post(base+"/chat/completions",json=payload)
    assert hits==["/v1/chat/completions"] and ledger.calls==1
    assert ledger.stop_reason=="request_limit"


def test_guard_refuses_model_and_budget_before_network():
    for model,budget,reason in [("other",1,"model_changed"),(FIXTURE.model,0,"estimated_budget_limit")]:
        ledger=Ledger(lambda r:None,max_calls=10,budget=budget,deadline=60,output_limit=512)
        with httpx.Client(transport=GuardedTransport(ledger,FIXTURE,FIXTURE.base_url,
                httpx.MockTransport(lambda req:pytest.fail("request escaped guard")))) as c:
            with pytest.raises(LimitReached):
                c.post(FIXTURE.base_url+"/chat/completions",json={"model":model,"max_tokens":256})
        assert ledger.calls==0 and ledger.stop_reason==reason


def test_memory_probe():
    with isolated_environment():
        row=memory_probe()
    assert row["passed"],row
    assert row["context"]["recall"]==1 and row["context"]["forbidden_hits"]==0


def test_campaign_fixture_all_stages(tmp_path):
    records=[]
    ledger=Ledger(records.append,max_calls=100,budget=100,deadline=120,output_limit=1024)
    with isolated_environment():
        result=run_campaign([FIXTURE],{"fixture":"fixture-only"},ledger,
            stages=["paired","memory","cognition","research"],repeats=1,output_limit=1024,
            live=False,emit=records.append)
    assert result["complete"] and result["structural_ok"],result
    assert result["finished_pairs"]==14
    groups=result["groups"]
    assert groups["fixture/paired/raw__plain"]["eligible_pairs"]==8, [
        (r["case_id"],r["variant"],r["result"]) for r in records
        if r["event"]=="arm_finished" and r["stage"]=="paired"]
    assert groups["fixture/paired/raw__plain"]["harness_passes"]==8
    assert groups["fixture/cognition/plain__cognitive"]["mechanism_activation"]["cognitive"]==1
    assert groups["fixture/research/plain__research"]["mechanism_activation"]["research"]==1, [
        r for r in records if r["event"]=="pair_finished" and r["stage"]=="research"]
    assert result["excluded_source_wire_hits"]==0
    assert result["wire_calls"]==sum(r["event"]=="wire_reserved" for r in records)


def test_context_ablation_compares_actual_wire_and_frozen_prompt(tmp_path):
    records=[]
    ledger=Ledger(records.append,max_calls=100,budget=100,deadline=120,output_limit=1024)
    with isolated_environment():
        result=run_campaign([FIXTURE],{"fixture":"fixture-only"},ledger,
            stages=["context"],repeats=1,output_limit=1024,live=False,emit=records.append)
    assert result["complete"] and result["structural_ok"],result
    group=result["groups"]["fixture/context/context_full__context_adaptive"]
    assert group["eligible_pairs"]==8 and group["ties"]==8
    assert group["prompt_profiles"]["raw"]["full"]==8
    assert group["prompt_profiles"]["harness"]["compact"]==8
    size=group["paired_metrics"]["body_bytes"]
    assert size["harness_mean"]<0.6*size["raw_mean"]
    assert result["wire_calls"]==16


def test_individual_series_switch_and_plan(tmp_path,capsys):
    parser=build_parser()
    args=parser.parse_args(["evals","campaign","--list-series"])
    assert args.func(args)==0
    catalog=json.loads(capsys.readouterr().out)
    assert len(catalog["series"])==26
    args=parser.parse_args(["evals","campaign","--plan","--repeats","2","--series",
                            "research:research.tools","context:fr.arithmetic"])
    assert args.func(args)==0
    plan=json.loads(capsys.readouterr().out)
    assert plan["planned_pairs"]==4
    assert set(plan["series"])=={"research:research.tools","context:fr.arithmetic"}
    for selection in [["--series","unknown"],["--stages","memory","--series","research"]]:
        args=parser.parse_args(["evals","campaign","--plan",*selection])
        with pytest.raises(SystemExit):
            args.func(args)
    records=[]
    ledger=Ledger(records.append,max_calls=10,budget=100,deadline=60,output_limit=1024)
    with isolated_environment():
        report=run_campaign([FIXTURE],{"fixture":"fixture-only"},ledger,
            stages=["paired","context"],series=["context:fr.arithmetic"],repeats=1,
            output_limit=1024,live=False,emit=records.append)
    assert report["complete"] and report["structural_ok"]
    assert report["planned_pairs"]==report["finished_pairs"]==1
    assert list(report["groups"])==["fixture/context/context_full__context_adaptive"]
    assert report["wire_calls"]==2


def test_opt_in_complex_series_runs_accepted_advice_and_preserves_legacy_default():
    from evals.cognitive_cases import complex_cases
    from evals.campaign import resolve_series
    assert len(resolve_series(None, None)[1]) == 14
    assert len(complex_cases()) == 4
    records=[]
    ledger=Ledger(records.append,max_calls=100,budget=100,deadline=120,output_limit=1024)
    with isolated_environment():
        result=run_campaign([FIXTURE],{"fixture":"fixture-only"},ledger,
            stages=["cognition_complex"],repeats=1,output_limit=1024,live=False,emit=records.append)
    assert result["complete"] and result["structural_ok"],result
    assert result["finished_pairs"]==4
    groups=result["groups"]
    cognitive=groups["fixture/cognition_complex/plain__cognitive"]
    delegated=groups["fixture/cognition_complex/plain__delegate"]
    assert cognitive["mechanism_activation"]["critic_accepted"]==2
    assert delegated["mechanism_activation"]["delegate_accepted"]==2
    assert len(cognitive["by_case"])==len(delegated["by_case"])==2
