"""Measurement witnesses, not evidence of live model intelligence."""
import pytest
from evals.paired import load_cases, run_fixture, score, summarize, totals


def test_strict_oracle_rejects_keywords_and_wrong_types():
    case={"kind":"exact","expected":"FAUX"}
    assert score(case,"FAUX")==1
    assert score(case,"FAUX est une mauvaise réponse")==0
    obj={"kind":"json","expected":{"a":1}}
    assert score(obj,'{"a":1}')==1
    for bad in ['{"a":true}','{"a":1.0}','{"a":0,"a":1}','prefix {"a":1}','{"a":1,"b":2}','{"a":NaN}']:
        assert score(obj,bad)==0


def test_unknown_cost_or_tokens_never_zero_filled():
    r=totals([{"ok":True,"input_tokens":10,"cost_usd":0.001},
              {"ok":False,"input_tokens":None,"cost_usd":None}])
    assert r["input_tokens"]=={"known_subtotal":10,"known_calls":1,"unknown_calls":1,"total":None}
    assert r["cost_usd"]["known_subtotal"]==0.001
    assert r["cost_usd"]["total"] is None and r["failed_calls"]==1
    assert totals([])["cost_usd"]["total"] is None


def test_summary_does_not_count_failed_or_unmatched_as_quality():
    pairs=[{"comparable_settings":True,"raw":{"status":"complete","score":0,"wall_ms":1},
            "harness":{"status":"complete","score":1,"wall_ms":2}},
           {"comparable_settings":False,"raw":{"status":"complete","score":1,"wall_ms":1},
            "harness":{"status":"complete","score":0,"wall_ms":2}},
           {"comparable_settings":True,"raw":{"status":"complete","score":1,"wall_ms":1},
            "harness":{"status":"failed","score":None,"wall_ms":2}}]
    s=summarize(pairs)
    assert s["eligible_pairs"]==1 and s["ineligible_pairs"]==2
    assert s["harness_wins"]==1 and s["paired_score_delta"]==1
    assert s["arm_failures"]=={"raw":0,"harness":1}
    assert s["paired_metrics"]["wall_ms"]["mean_delta"]==1
    assert s["paired_metrics"]["cost_usd"]["pairs"]==0
    assert s["paired_metrics"]["cost_usd"]["mean_delta"] is None


@pytest.mark.parametrize("missing_usage",[False,True])
def test_real_harness_and_raw_share_streaming_fixture_and_settings(monkeypatch,tmp_path,missing_usage):
    monkeypatch.setenv("DM_DATA_ROOT",str(tmp_path))
    monkeypatch.setenv("DM_RESEARCH_OFFLINE","1")
    cases=load_cases()[:2]
    pairs=run_fixture(cases,missing_usage=missing_usage)
    summary=summarize(pairs)
    assert summary["eligible_pairs"]==2, pairs
    assert summary["ties"]==2 and summary["paired_score_delta"]==0
    assert summary["paired_metrics"]["body_bytes"]["mean_delta"]>0
    assert summary["paired_metrics"]["input_tokens"]["pairs"]==(0 if missing_usage else 2)
    assert pairs[0]["order"]==["raw","harness"] and pairs[1]["order"]==["harness","raw"]
    for p in pairs:
        assert p["raw"]["score"]==p["harness"]["score"]==1
        raw,harness=p["raw"],p["harness"]
        assert raw["wire"][0]["message_count"]==1 and not raw["wire"][0]["system_present"]
        assert harness["wire"][0]["system_present"] and harness["contexts"]
        assert harness["wire"][0]["bytes"]>raw["wire"][0]["bytes"]
        assert len(raw["calls"])==1 and len(harness["calls"])==1
        assert raw["visible_ttft_ms"] is not None and harness["visible_ttft_ms"] is not None
        assert raw["totals"]["input_tokens"]["total"]==(None if missing_usage else 100)
        assert harness["totals"]["input_tokens"]["total"]==(None if missing_usage else 100)
