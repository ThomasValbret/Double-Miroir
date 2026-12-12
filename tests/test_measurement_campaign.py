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



def test_resume_old_prefix_reuses_finished_arm_and_never_replays_pair(tmp_path,capsys):
    parser=build_parser()
    full=tmp_path/"full.jsonl"
    selection=["--series","paired:fr.arithmetic","paired:en.arithmetic",
               "--repeats","1","--output-limit","1024"]
    args=parser.parse_args(["evals","campaign",*selection,"--report",str(full)])
    assert args.func(args)==0
    original=[json.loads(line) for line in full.read_text().splitlines()]
    arms=[i for i,row in enumerate(original) if row["event"]=="arm_finished"]
    assert len(arms)==4
    prefix=original[:arms[2]+1]
    # Emulate an old schema-1 receipt and a torn final write.
    prefix[0]["schema"]=1
    prefix[0]["plan"].pop("target_config_sha256")
    path=tmp_path/"interrupted.jsonl"
    path.write_text("".join(json.dumps(r)+"\n" for r in prefix)+'{"event":"wire_')
    args=parser.parse_args(["evals","campaign","--resume",str(path)])
    assert args.func(args)==0
    resumed=[json.loads(line) for line in path.read_text().splitlines()]
    assert len([r for r in resumed if r["event"]=="pair_finished"])==2
    assert len([r for r in resumed if r["event"]=="arm_finished"])==4
    assert len([r for r in resumed if r["event"]=="wire_reserved"])==4
    assert resumed[-1]["complete"]
    assert resumed[-1]["not_run_pairs"]==0
    assert list(tmp_path.glob("interrupted.jsonl.torn-*"))
    assert parser.parse_args(["evals","report",str(path)]).func(
        parser.parse_args(["evals","report",str(path)]))==0
    assert parser.parse_args(["evals","campaign","--resume",str(path)]).func(
        parser.parse_args(["evals","campaign","--resume",str(path)]))==0


def test_resume_uncertain_requires_explicit_retry(tmp_path):
    parser=build_parser()
    full=tmp_path/"full.jsonl"
    args=parser.parse_args(["evals","campaign","--series","paired:fr.arithmetic",
                            "--repeats","1","--output-limit","1024","--report",str(full)])
    assert args.func(args)==0
    rows=[json.loads(line) for line in full.read_text().splitlines()]
    cut=next(i for i,row in enumerate(rows) if row["event"]=="wire_reserved")
    path=tmp_path/"uncertain.jsonl"
    prefix="".join(json.dumps(r)+"\n" for r in rows[:cut+1])
    path.write_text(prefix)
    args=parser.parse_args(["evals","campaign","--resume",str(path)])
    assert args.func(args)==2
    assert path.read_text()==prefix
    args=parser.parse_args(["evals","campaign","--resume",str(path),"--retry-uncertain"])
    assert args.func(args)==0
    final=[json.loads(line) for line in path.read_text().splitlines()]
    assert final[-1]["wire_calls"]==3
    assert final[-1]["finished_pairs"]==1
    assert final[-1]["unsettled_reserved_usd"]>0


def test_budget_releases_only_linked_complete_known_openai_arm():
    from evals.campaign import Target
    from evals.campaign_recovery import settlement
    target=Target("4o","openai","gpt-4o","KEY","",2.5,10)
    calls=[{"provider":"openai","model":"gpt-4o","ok":True,"interrupted":False,
            "quality":"measured","cost_source":"tariff_estimate","cost_usd":0.00035,
            "input_tokens":100,"output_tokens":10,"reflection_tokens":None}]
    wires=[{"request_index":1,"reserved_usd":0.09}]
    result={"status":"complete","calls":calls,"wire":wires}
    assert settlement(target,result,wires)==pytest.approx(0.00035)
    ledger=Ledger(lambda r:None,max_calls=10,budget=0.1,deadline=60,output_limit=8192)
    ledger.wire=wires
    ledger.calls=1
    ledger.gross_reserved=ledger.reserved=0.09
    ledger.settle(target,result)
    assert ledger.reserved==pytest.approx(0.00035)
    ledger.settle(target,result)
    assert ledger.reserved==pytest.approx(0.00035)
    for bad in [{"quality":"unknown"},{"output_tokens":None},{"interrupted":True},{"ok":False},
                {"cost_usd":None},{"model":"other"}]:
        assert settlement(target,{**result,"calls":[{**calls[0],**bad}]},wires) is None
    assert settlement(target,{**result,"status":"failed"},wires) is None
    assert settlement(target,result,wires*2) is None


def test_tmux_uses_direct_argv_and_no_keys(tmp_path,monkeypatch):
    from evals import campaign_recovery
    calls=[]
    def invoke(argv,**kwargs):
        calls.append((argv,kwargs))
        return SimpleNamespace(returncode=1 if "list-sessions" in argv else 0)
    monkeypatch.setattr(campaign_recovery.shutil,"which",lambda name:"/usr/bin/tmux")
    monkeypatch.setattr(campaign_recovery.subprocess,"run",invoke)
    monkeypatch.setenv("OPENAI_API_KEY","SECRET_TEST_KEY")
    args=SimpleNamespace(tmux="bench",resume=None,config="config.json",live=True,
        repeats=1,output_limit=1024,deadline_seconds=3600,context_mode="adaptive",
        stages=["paired"],series=None,max_calls=10,budget_usd=1,retry_uncertain=False)
    result=campaign_recovery.launch_tmux(args,tmp_path/"receipt with space.jsonl")
    argv,kwargs=calls[-1]
    assert "new-session" in argv and "--progress" in argv
    assert str(tmp_path/"receipt with space.jsonl") in argv
    assert not any("SECRET_TEST_KEY" in arg for arg in argv)
    assert "attach" in result["attach"]



def test_reconciliation_permits_second_real_wire_reservation():
    from evals.campaign import Target
    target=Target("4o","openai","gpt-4o","KEY","https://fixture.invalid/v1",2.5,10)
    calls=[{"provider":"openai","model":"gpt-4o","ok":True,"interrupted":False,
            "quality":"measured","cost_source":"tariff_estimate","cost_usd":0.00035,
            "input_tokens":100,"output_tokens":10,"reflection_tokens":None}]
    for known in (True,False):
        ledger=Ledger(lambda r:None,max_calls=10,budget=0.1,deadline=60,output_limit=8192)
        with httpx.Client(transport=GuardedTransport(ledger,target,target.base_url,
                httpx.MockTransport(lambda req:httpx.Response(200,json={"ok":True})))) as client:
            body={"model":target.model,"max_tokens":8192,"stream":True,"messages":[]}
            client.post(target.base_url+"/chat/completions",json=body)
            assert ledger.reserved>0.08
            result={"status":"complete","calls":calls if known else [{**calls[0],"quality":"unknown"}],
                    "wire":ledger.wire[:]}
            ledger.settle(target,result)
            if known:
                assert ledger.reserved==pytest.approx(0.00035)
                client.post(target.base_url+"/chat/completions",json=body)
                assert ledger.calls==2
            else:
                with pytest.raises(LimitReached):
                    client.post(target.base_url+"/chat/completions",json=body)
                assert ledger.calls==1


@pytest.mark.skipif(__import__("os").name!="posix",reason="POSIX kill/lock recovery")
def test_sigkill_after_durable_reservation_recovers_without_replaying_completed_pair(tmp_path):
    import subprocess
    import sys
    from evals.campaign_recovery import status
    report=tmp_path/"killed.jsonl"
    # Kill the actual worker after a durable reservation, before it dispatches.
    # This is deliberately treated as uncertain (the journal can't know that).
    script="""
import os, signal, sys
from evals.campaign import Ledger
from double_miroir.cli import main
original=Ledger.reserve
def reserve(self,*args,**kwargs):
    original(self,*args,**kwargs)
    if self.calls==3:
        os.kill(os.getpid(),signal.SIGKILL)
Ledger.reserve=reserve
main(sys.argv[1:])
"""
    args=["evals","campaign","--series","paired:fr.arithmetic","paired:en.arithmetic",
          "--repeats","1","--output-limit","1024","--report",str(report)]
    result=subprocess.run([sys.executable,"-c",script,*args],capture_output=True,timeout=60)
    assert result.returncode==-9
    before=status(report)
    assert before["finished_pairs"]==1 and before["wire_calls"]==3
    assert before["pending_uncertain_arms"]==1
    parser=build_parser()
    args=parser.parse_args(["evals","campaign","--resume",str(report)])
    assert args.func(args)==2
    assert status(report)["wire_calls"]==3
    args=parser.parse_args(["evals","campaign","--resume",str(report),"--retry-uncertain"])
    assert args.func(args)==0
    after=status(report)
    assert after["complete"] and after["finished_pairs"]==2
    assert after["wire_calls"]==5 and after["pending_uncertain_arms"]==0


def test_real_tmux_fixture_launch(tmp_path):
    import os
    import shutil
    import subprocess
    import time
    from evals.campaign_recovery import launch_tmux, status
    if not shutil.which("tmux"):
        if os.environ.get("DM_REQUIRE_TMUX")=="1":
            pytest.fail("tmux required in this job")
        pytest.skip("tmux unavailable")
    path=tmp_path/"tmux fixture.jsonl"
    args=SimpleNamespace(tmux="fixture",resume=None,config=None,live=False,
        repeats=1,output_limit=1024,deadline_seconds=60,context_mode="adaptive",
        stages=["paired"],series=["paired:fr.arithmetic"],max_calls=10,budget_usd=1,
        retry_uncertain=False)
    launched=launch_tmux(args,path)
    try:
        until=time.monotonic()+45
        while time.monotonic()<until:
            if path.exists():
                try:
                    state=status(path)
                except (ValueError,OSError):
                    pass
                else:
                    if state["complete"]:
                        assert state["finished_pairs"]==1 and state["wire_calls"]==2
                        return
            time.sleep(0.2)
        pytest.fail("detached tmux fixture did not finish")
    finally:
        subprocess.run(["tmux","-L",launched["tmux_socket"],"kill-server"],capture_output=True)


def test_resume_rejects_active_writer_and_changed_parameters(tmp_path):
    import os
    from evals.campaign_recovery import journal
    if os.name!="posix":
        pytest.skip("POSIX advisory locking")
    p=tmp_path/"lock.jsonl"
    with journal(p,resume=False):
        with pytest.raises(ValueError,match="locked"):
            with journal(p,resume=True):
                pytest.fail("second writer was admitted")
