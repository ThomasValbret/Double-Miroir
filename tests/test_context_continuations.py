"""Offline contract witnesses for loss-aware native continuation replay."""
import json
from uuid import uuid4

import pytest

from double_miroir.adapters.providers.packs import openai_pack, anthropic_pack, gemini_pack
from double_miroir.app.context.continuations import reconstruct, read_observation, observation_ref


@pytest.mark.parametrize("pack", [openai_pack(model="gpt-4o"),
    anthropic_pack(model="claude-sonnet-4-5"), gemini_pack(model="gemini-2.0-flash")])
def test_reconstruction_keeps_native_pairs_and_last_result(pack):
    base = [{"role": "system", "content": "POLICY"},
            {"role": "user", "content": "CURRENT"}]
    old = {"tool": "workspace.read", "call_id": "c1", "ok": True,
           "output": {"text": "old " * 4000 + "TAIL-WITNESS"}}
    recent = {"tool": "workspace.read", "call_id": "c2", "ok": True,
              "output": {"text": "LATEST"}}
    batches = [
        {"calls": [{"id": o["call_id"], "name": "workspace-read",
                    "arguments": "{}", "thought_signature": "sig-witness"}],
         "observations": [o]} for o in (old, recent)]
    full, refs0 = reconstruct(pack, base, batches, query="witness",
                              target_chars=999999, allow_references=True)
    compact, refs = reconstruct(pack, base, batches, query="witness",
                                 target_chars=4000, allow_references=True)
    assert not refs0 and refs == [observation_ref(old)]
    assert compact[:2] == base
    assert len(compact) == len(full)
    assert len(json.dumps(compact)) < len(json.dumps(full))
    assert "LATEST" in json.dumps(compact)
    assert "c1" in json.dumps(compact) and "c2" in json.dumps(compact)
    if pack.tool_dialect == "gemini-tools":
        assert "sig-witness" in json.dumps(compact)
    assert old["output"]["text"].endswith("TAIL-WITNESS")
    recovered = read_observation([old], refs[0], offset=16000)
    assert recovered["ok"] and "TAIL-WITNESS" in recovered["text"]


def test_replay_does_not_bypass_memory_and_file_tools():
    for name in ("memory.recall", "files.read"):
        obs = {"tool": name, "call_id": "c", "output": {"text": "SECRET"}}
        assert not read_observation([obs], observation_ref(obs))["ok"]
    assert not read_observation([], "foreign")["ok"]


def test_final_synthesis_only_reuses_previously_exposed_refs():
    pack = openai_pack(model="gpt-4o")
    obs = [{"tool": "workspace.read", "call_id": f"c{i}", "ok": True,
            "output": {"text": "data " * 3000}} for i in range(3)]
    batches = [{"calls": [{"id": o["call_id"], "name": "workspace-read",
                           "arguments": "{}"}], "observations": [o]} for o in obs]
    _, refs = reconstruct(pack, [], batches, query="data", target_chars=100,
                          allow_references=True, permitted_refs={observation_ref(obs[0])})
    assert refs == [observation_ref(obs[0])]
