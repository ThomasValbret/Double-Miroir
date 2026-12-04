"""Independent, non-billable regression tests for the first repair lot."""
import json
import re
from uuid import uuid4

import pytest

from double_miroir.adapters.providers.packs import openai_pack, anthropic_pack, gemini_pack
from double_miroir.adapters.providers.tool_dialect import prepare_tools_for_pack
from double_miroir.app.tools.wire import to_wire_name, from_wire_name, sourced_preload_message
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS
from double_miroir.app.generation.outcome import outcome_from_finish, CompletionOutcome


@pytest.mark.parametrize("pack", [openai_pack(model="gpt-4o"),
    anthropic_pack(model="claude-sonnet-4-5"), gemini_pack(model="gemini-2.0-flash")])
def test_all_announced_names_match_provider_grammar(pack):
    names = list(CHAT_SUPPORTED_TOOLS)
    wires = [to_wire_name(n) for n in names]
    assert len(set(wires)) == len(names)
    assert all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n) for n in wires)
    assert [from_wire_name(n) for n in wires] == names
    defs = prepare_tools_for_pack(pack, [(n, "test", {"type": "object"}) for n in names])
    for tool in defs:
        name = (tool.get("function") or tool)["name"]
        assert name in wires


def test_preload_keeps_valid_json_and_tail():
    msg = sourced_preload_message({"tool": "files.read", "output": {
        "text": "é" * 5000, "tail": "END", "ok": True}})
    assert json.loads(msg["content"].split("\n", 1)[1])["tail"] == "END"


def test_pending_calls_and_overflow_not_success():
    assert outcome_from_finish("tool_calls") is CompletionOutcome.LIMIT
    assert outcome_from_finish("tool_limit") is CompletionOutcome.LIMIT
    assert outcome_from_finish("context_overflow") is CompletionOutcome.REFUSE
