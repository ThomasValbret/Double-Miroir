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
    assert defs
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



def test_intent_respects_no_web_and_drafting():
    from double_miroir.app.conversation.intake import _heuristic_intent
    from double_miroir.app.tools.execution import extract_python_source
    assert not _heuristic_intent("Ne cherche pas sur le web").recherche_web
    assert not _heuristic_intent("Écris un script Python").code
    assert _heuristic_intent("Quels sont les derniers changements réglementaires ?").recherche_web
    assert extract_python_source("Calcule la moyenne de ces données") == ""


def test_scoped_file_reader_ignores_fixture_cache():
    from double_miroir.app.tools.files import FileReadTool
    from double_miroir.app.tools.evidence import EvidenceRegister
    tool = FileReadTool(EvidenceRegister())
    tool.put_fixture("secret.txt", b"private bytes", alias="forged")
    tool.set_scope_resolver(lambda **kwargs: None)
    assert not tool.read("secret.txt", run_id=uuid4(), profile_id=uuid4())["ok"]
    assert not tool.read(attachment_id="forged", run_id=uuid4(), profile_id=uuid4())["ok"]


def test_research_tool_scope_rejects_other_owner():
    from double_miroir.app.tools.builtin import build_read_tool_stack
    from double_miroir.domain.entities import WorkerKind
    stack = build_read_tool_stack()
    owner, project = uuid4(), uuid4()
    job = stack.research.workers.create(kind=WorkerKind.RESEARCH, goal="private",
                                        profile_id=owner, project_id=project)
    for name in ("research.status", "research.cancel"):
        denied = stack.invoker.invoke(name, {"job_id": str(job.id),
            "profile_id": str(uuid4()), "project_id": str(project)},
            idempotency_key=str(uuid4()))
        assert denied.output["refused"]
    allowed = stack.invoker.invoke("research.status", {"job_id": str(job.id),
        "profile_id": str(owner), "project_id": str(project)}, idempotency_key=str(uuid4()))
    assert allowed.output["ok"]


def test_four_dependent_native_calls_through_http_transport():
    import httpx
    from double_miroir.adapters.providers import ProviderGateway
    from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
    from double_miroir.app.conversation import ChatInferenceConfig, ConversationService
    from double_miroir.domain.states import RunState

    steps = [
        ("workspace-write", {"path": "a.txt", "content": "alpha"}),
        ("workspace-read", {"path": "a.txt"}),
        ("workspace-modify", {"path": "a.txt", "find": "alpha", "replace": "beta"}),
        ("workspace-read", {"path": "a.txt"}),
    ]
    requests = []

    def handler(request):
        body = json.loads(request.content)
        assert body["stream"] is True
        requests.append(body)
        n = len(requests) - 1
        names = {t["function"]["name"] for t in body.get("tools", [])}
        assert all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) for name in names)
        native = [m for m in body["messages"] if m.get("tool_calls")]
        results = [m for m in body["messages"] if m["role"] == "tool"]
        assert len(native) == len(results) == n
        assert [m["tool_call_id"] for m in results] == [
            m["tool_calls"][0]["id"] for m in native
        ]
        if n == 2:
            assert "alpha" in results[-1]["content"]
        if n == 4:
            assert "beta" in results[-1]["content"]
        if n < len(steps):
            name, args = steps[n]
            assert name in names
            delta = {"tool_calls": [{"index": 0, "id": f"call_{n}",
                     "type": "function", "function": {"name": name,
                     "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            delta = {"content": "Fichier vérifié."}
            finish = "stop"
        events = [
            {"choices": [{"delta": delta}]},
            {"choices": [{"delta": {}, "finish_reason": finish}],
             "usage": {"prompt_tokens": 100, "completion_tokens": 20}},
        ]
        return httpx.Response(200, content="".join(
            "data: " + json.dumps(e) + "\n\n" for e in events
        ) + "data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"})

    gateway = ProviderGateway(register_http=False)
    gateway.register(OpenAICompatibleProvider(
        pack=openai_pack(model="gpt-4o"),
        base_url="https://example.test/v1", api_key="fixture",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ))
    svc = ConversationService(gateway=gateway, inference=ChatInferenceConfig(
        max_tool_iterations=6, enable_async_memory=False, enable_compaction=False))
    profile, _ = svc.bootstrap_profile(email="native-chain@example.test", display_name="Test")
    conv = svc.create_conversation(profile_id=profile.id, title="Chain")
    run, _ = svc.send_message(conversation_id=conv.id, actor=profile.id,
        content="Dans le workspace, écris un fichier puis lis et modifie son contenu.",
        provider="openai", start_executor=False)
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE
    work = svc.orchestrator.working_memory(run.id)
    assert len(requests) == 5
    assert len(work["tool_rounds"]) == 4
    assert work["tool_calls_executed"] == 4
    assert all(o["ok"] for o in work["tool_observations"])


def test_continuations_count_against_run_budget():
    from double_miroir.app.usage.normalize import NormalizedUsage, apply_usage_to_budget
    from double_miroir.domain.entities import Budget
    assert apply_usage_to_budget(Budget(), NormalizedUsage(kind="main_after_tools")).steps_used == 1
    assert outcome_from_finish("budget_exceeded") is CompletionOutcome.BUDGET


def test_execution_receipt_projection_preserves_results_not_diagnostics():
    from double_miroir.app.tools.wire import observation_for_model
    from double_miroir.adapters.providers.base import ToolCallDelta
    from double_miroir.adapters.providers.tool_dialect import continuation_after_tools
    obs = {"tool": "code.exec", "call_id": "c1", "receipt_id": "r1", "ok": True,
           "output": {"ok": True, "stdout": "60", "stderr": "",
                      "demo_limited": True, "status": "demo_limited",
                      "guarantees": {"notes": ["diagnostic" * 1000]},
                      "assets": [{"id": "download-id", "filename": "out.csv",
                                  "parse_result": {"text": "duplicate" * 1000}},
                                 {"publish_failed": True, "error": "disk full"}]}}
    projected = observation_for_model(obs)
    assert projected["receipt_id"] == "r1"
    assert projected["output"]["stdout"] == "60"
    assert projected["output"]["demo_limited"]
    assert projected["output"]["assets"][0]["id"] == "download-id"
    assert projected["output"]["assets"][1]["publish_failed"]
    assert "guarantees" not in projected["output"]
    assert "parse_result" not in projected["output"]["assets"][0]
    assert "guarantees" in obs["output"]
    preload = json.loads(sourced_preload_message(obs)["content"].split("\n", 1)[1])
    assert preload["stdout"] == "60" and preload["receipt_id"] == "r1"
    cont = continuation_after_tools(openai_pack(model="gpt-4o"),
        tool_calls=[ToolCallDelta(id="c1", name="code.exec", arguments="{}")],
        observations=[obs])
    native = json.loads(cont[-1]["content"])
    assert native["output"]["assets"][0]["id"] == "download-id"
    assert len(cont[-1]["content"]) < 1500
