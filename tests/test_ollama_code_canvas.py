"""Ollama adapted pack + code canvas artifacts (no live smoke)."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx

from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import ollama_pack, openai_pack
from double_miroir.adapters.providers.tool_dialect import prepare_tools_for_pack
from double_miroir.app.artifacts import ArtifactManager, promote_code_to_artifacts
from double_miroir.app.artifacts.code_canvas import extract_fenced_blocks
from double_miroir.app.conversation import ConversationService
from double_miroir.domain.entities import ArtifactKind, MessageRole
from double_miroir.domain.states import RunState


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def _sse_reply(text: str) -> httpx.Response:
    payload = (
        f'data: {{"choices":[{{"delta":{{"content":{json.dumps(text)}}}}}]}}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    )
    return httpx.Response(200, content=payload)


def test_ollama_pack_is_adapted_not_generic():
    pack = ollama_pack(model="llama3.2")
    assert pack.provider == "ollama"
    assert pack.tool_dialect == "ollama-tools"
    assert pack.data_residency == "local"
    assert pack.cost_per_1k_tokens_usd == 0.0
    assert "ollama" in pack.prompt_adaptation.lower()
    assert pack.capabilities.tools is True
    assert pack.prompt_adaptation != openai_pack(model="llama3.2").prompt_adaptation


def test_ollama_tool_dialect_maps_to_openai_wire():
    tools = [("search.cited", "search", {"type": "object", "properties": {}})]
    shaped = prepare_tools_for_pack(ollama_pack(model="m"), tools)
    assert shaped[0]["type"] == "function"
    assert shaped[0]["function"]["name"] == "search.cited"


def test_ollama_mock_http_uses_dedicated_pack():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        assert body["model"] == "llama3.2"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": "local-ok"}, "finish_reason": "stop"}
                ],
                "usage": {"total_tokens": 3},
            },
        )

    prov = OpenAICompatibleProvider(
        pack=ollama_pack(model="llama3.2"),
        base_url="http://ollama.test/v1",
        api_key="ollama",
        client=_mock_client(handler),
    )
    assert prov.pack.tool_dialect == "ollama-tools"
    result = prov.complete(CompletionRequest(messages=[{"role": "user", "content": "hi"}]))
    assert "local-ok" in result.text


def test_selecting_ollama_auto_applies_pack():
    gateway = ProviderGateway(register_http=False)
    gateway.register(
        OpenAICompatibleProvider(
            pack=ollama_pack(model="llama3.2"),
            base_url="http://ollama.test/v1",
            api_key="ollama",
            client=_mock_client(lambda r: _sse_reply("ok")),
        )
    )
    svc = ConversationService(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="o@ex.com", display_name="O")
    conv = svc.create_conversation(profile_id=profile.id, title="t")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping",
        provider="ollama",
    )
    assert run.provider == "ollama"
    assert run.model == "llama3.2"
    events = svc.orchestrator.journal.list_events(run.id)
    pack_evt = next(e for e in events if e.event_type == "run.pack_applied")
    assert pack_evt.payload["tool_dialect"] == "ollama-tools"
    assert pack_evt.payload["auto"] is True
    working = svc.orchestrator.working_memory(run.id)
    assert working["active_pack"]["tool_dialect"] == "ollama-tools"
    list(svc.stream_run(run.id))
    assert svc.orchestrator.get(run.id).state is RunState.COMPLETE


def test_extract_and_promote_code_outside_messages():
    text = "Voici un script:\n\n```python\n" + ("print('hello')\n" * 8) + "```\n\nfin."
    blocks = extract_fenced_blocks(text)
    assert len(blocks) == 1
    assert blocks[0].language == "python"

    mgr = ArtifactManager()
    profile = uuid4()
    rewritten, refs = promote_code_to_artifacts(
        text, manager=mgr, profile_id=profile, conversation_id=uuid4()
    )
    assert len(refs) == 1
    assert "print('hello')" not in rewritten
    assert f"[artifact:{refs[0].artifact_id}" in rewritten
    art = mgr.get(refs[0].artifact_id, actor=profile)
    assert art.kind is ArtifactKind.CODE
    assert art.language == "python"
    body = mgr.read_content(art.id, actor=profile).decode()
    assert "print('hello')" in body


def test_artifact_diff_edit_restore():
    mgr = ArtifactManager()
    profile = uuid4()
    art, _ = mgr.create(
        profile_id=profile,
        title="a.py",
        content="a = 1\n",
        kind=ArtifactKind.CODE,
        language="python",
    )
    mgr.add_version(artifact_id=art.id, actor=profile, content="a = 2\n", summary="edit")
    diff = mgr.diff(art.id, actor=profile, from_version=1, to_version=2)
    assert diff["changed"] is True
    assert "a = 1" in diff["unified"]
    restored = mgr.restore(art.id, actor=profile, version=1)
    assert restored.version == 3
    assert mgr.read_content(art.id, actor=profile) == b"a = 1\n"


def test_finalize_promotes_code_refs_on_assistant_message():
    code = "```python\n" + ("x = 1\n" * 10) + "```"
    gateway = ProviderGateway(register_http=False)
    gateway.register(
        OpenAICompatibleProvider(
            pack=ollama_pack(model="llama3.2"),
            base_url="http://ollama.test/v1",
            api_key="ollama",
            client=_mock_client(lambda r: _sse_reply(f"Done.\n{code}")),
        )
    )
    svc = ConversationService(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="c@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id, title="code")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="write code",
        provider="ollama",
    )
    list(svc.stream_run(run.id))
    run = svc.get_run(run.id)
    assert run.state is RunState.COMPLETE
    msgs = svc.list_messages(conv.id, actor=profile.id)
    assistant = [m for m in msgs if m.role is MessageRole.ASSISTANT][-1]
    assert assistant.artifact_refs
    assert "x = 1" not in assistant.content
    ref = assistant.artifact_refs[0]
    stored = svc.artifacts.read_content(ref.artifact_id, actor=profile.id).decode()
    assert "x = 1" in stored
