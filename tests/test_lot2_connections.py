"""Lot 2 — connexions durables, routage A≠B, propriétaire, capacités, cache."""

from __future__ import annotations

import httpx
from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.adapters.persistence.connection_store import MemoryConnectionStore
from double_miroir.adapters.providers.anthropic import AnthropicProvider, _to_anthropic_messages
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.model_bind import bind_provider_model, pack_with_model
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import anthropic_pack, openai_compatible_pack, openai_pack
from double_miroir.adapters.providers.required import require_production_ready, status_for
from double_miroir.app.connections import ConnectionService, SecretBox, effective_capabilities
from double_miroir.app.connections.materialize import sync_connection_to_gateway
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.domain.entities import MessageRole
from double_miroir.domain.errors import IsolationError, PolicyDeniedError
from double_miroir.domain.states import RunState
from uuid import uuid4


def test_zero_live_providers_startup_ok(monkeypatch):
    monkeypatch.delenv("DM_STRICT_LIVE_PROVIDERS", raising=False)
    require_production_ready(registered=set())
    st = status_for("openai", registered=False)
    assert st.required is False


def test_secret_box_roundtrip_never_in_public_dict():
    box = SecretBox()
    sealed = box.seal("sk-test-secret")
    assert "sk-test-secret" not in sealed
    assert box.open(sealed) == "sk-test-secret"
    svc = ConnectionService(box=box)
    conn = svc.add(kind="openai", label="O", api_key="sk-test-secret", models=["gpt-4o", "gpt-4o-mini"])
    pub = conn.public_dict()
    assert "api_key" not in pub
    assert "api_key_sealed" not in pub
    assert pub["has_secret"] is True
    assert pub["wire_ids"] == ["openai::gpt-4o", "openai::gpt-4o-mini"]
    assert "sk-test-secret" not in str(pub)
    assert "effective_capabilities" in pub


def test_two_models_same_provider_distinct_wire_ids():
    pack_a = pack_with_model(openai_pack(model="gpt-4o"), "gpt-4o")
    pack_b = pack_with_model(openai_pack(model="gpt-4o"), "gpt-4o-mini")
    assert pack_a.model != pack_b.model
    assert f"openai::{pack_a.model}" != f"openai::{pack_b.model}"


def test_send_message_freezes_model_and_effort():
    gateway = ProviderGateway(register_http=False)
    gateway.register(
        OpenAICompatibleProvider(
            pack=openai_pack(model="gpt-4o"),
            base_url="https://example.test/v1",
            api_key="k",
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda r: httpx.Response(
                        200,
                        content=(
                            'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                            "data: [DONE]\n\n"
                        ),
                    )
                ),
                timeout=5.0,
            ),
        )
    )
    # No ConnectionService row: gateway resolve + model bind (freeze path without live HTTP).
    svc = ConversationService(
        gateway=gateway,
        connections=ConnectionService(),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="lot2@ex.com", display_name="L")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="openai",
        model="gpt-4o-mini",
        effort="rapide",
        start_executor=False,
    )
    assert run.model == "gpt-4o-mini"
    working = svc.orchestrator.working_memory(run.id)
    assert working["effort"] == "rapide"
    assert working["wire_id"] == "openai::gpt-4o-mini"
    assert working["bound_model"] == "gpt-4o-mini"
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE


def test_portable_switch_keeps_thread_across_dialects():
    gateway = ProviderGateway(register_http=False)
    svc = ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="switch@ex.com", display_name="S")
    conv = svc.create_conversation(profile_id=profile.id)
    r1, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="tour 1 alpha",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(r1.id))
    r2, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="tour 2 beta",
        provider="mock-beta",
        start_executor=False,
    )
    list(svc.stream_run(r2.id))
    working = svc.orchestrator.working_memory(r2.id)
    assert working.get("portable_switch") is True
    msgs = svc.workspace.list_messages(conv.id, actor=profile.id)
    assert any(m.role is MessageRole.USER and "tour 1" in m.content for m in msgs)
    assert any(m.role is MessageRole.USER and "tour 2" in m.content for m in msgs)
    r3, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="tour 3 gamma",
        provider="mock-gamma",
        start_executor=False,
    )
    list(svc.stream_run(r3.id))
    assert svc.get_run(r3.id).state is RunState.COMPLETE


def test_endpoint_policy_rejects_insecure_custom():
    svc = ConnectionService()
    try:
        svc.add(kind="openai-compatible", base_url="http://evil.example", models=["m"])
        assert False, "expected PolicyDeniedError"
    except PolicyDeniedError:
        pass


def test_inference_test_requires_actual_response(monkeypatch):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    svc = ConversationService(gateway=gateway)
    _account, _profile, token = svc.auth.register(
        email="inf@ex.com",
        display_name="I",
        password="password-ok",
    )
    app = create_app(svc)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    ok = client.post(
        "/providers/test",
        headers=headers,
        json={"provider": "mock-alpha"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["ok"] is True
    assert body["inference"] is True
    assert body.get("sample")

    bad = client.post(
        "/providers/test",
        headers=headers,
        json={"provider": "openai"},
    )
    assert bad.status_code == 400
    assert bad.json()["ok"] is False
    assert bad.json().get("inference") is False


def test_bind_provider_model_changes_wire_model():
    inner = MockAlphaProvider()
    bound = bind_provider_model(inner, "alpha-custom")
    assert bound.pack.model == "alpha-custom"
    assert inner.pack.model != "alpha-custom" or bound is not inner


def test_two_openai_compat_a_ne_atteint_pas_b(monkeypatch):
    """Tour demandé sur connexion A doit frapper endpoint A, pas B."""
    calls: list[str] = []

    def handler_for(tag: str):
        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(tag + ":" + str(request.url))
            return httpx.Response(
                200,
                content=(
                    f'data: {{"choices":[{{"delta":{{"content":"{tag}"}}}}]}}\n\n'
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                    "data: [DONE]\n\n"
                ),
            )

        return handler

    store = MemoryConnectionStore()
    connections = ConnectionService(store=store)
    owner = uuid4()
    conn_a = connections.add(
        kind="openai-compatible",
        label="A",
        api_key="key-a",
        base_url="https://endpoint-a.example/v1",
        models=["model-shared"],
        profile_id=owner,
    )
    conn_b = connections.add(
        kind="openai-compatible",
        label="B",
        api_key="key-b",
        base_url="https://endpoint-b.example/v1",
        models=["model-shared"],
        profile_id=owner,
    )

    gateway = ProviderGateway(register_http=False)
    # Sync B last onto kind slot (regression: used to steal A's traffic).
    for c, tag in ((conn_a, "A"), (conn_b, "B")):
        sync_connection_to_gateway(gateway, connections, c)
        gateway.register(
            OpenAICompatibleProvider(
                pack=openai_compatible_pack(model="model-shared"),
                base_url=c.base_url,
                api_key=connections.reveal_secret(c.id),
                client=httpx.Client(
                    transport=httpx.MockTransport(handler_for(tag)), timeout=5.0
                ),
            )
        )
    assert gateway.get("openai-compatible").base_url.endswith("endpoint-b.example/v1")

    import double_miroir.app.connections.materialize as mat

    def _mat(conns, conn, *, model=""):
        tag = "A" if conn.id == conn_a.id else "B"
        return OpenAICompatibleProvider(
            pack=openai_compatible_pack(model=model or "model-shared"),
            base_url=conn.base_url,
            api_key=conns.reveal_secret(conn.id),
            client=httpx.Client(
                transport=httpx.MockTransport(handler_for(tag)), timeout=5.0
            ),
        )

    monkeypatch.setattr(mat, "materialize_provider", _mat)

    svc = ConversationService(
        gateway=gateway,
        connections=connections,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="ab@ex.com", display_name="AB")
    connections._items[conn_a.id].profile_id = profile.id  # noqa: SLF001
    connections._items[conn_b.id].profile_id = profile.id  # noqa: SLF001
    store.upsert(connections.get(conn_a.id))
    store.upsert(connections.get(conn_b.id))

    conv = svc.create_conversation(profile_id=profile.id)
    calls.clear()
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping A",
        provider="openai-compatible",
        model="model-shared",
        connection_id=conn_a.id,
        start_executor=False,
    )
    working = svc.orchestrator.working_memory(run.id)
    assert working["connection_id"] == str(conn_a.id)
    assert working["endpoint"] == "https://endpoint-a.example/v1"
    assert working["connection_identity"]["revision"] == conn_a.revision
    list(svc.stream_run(run.id))
    assert calls and all(c.startswith("A:") for c in calls)
    assert svc.get_run(run.id).state is RunState.COMPLETE

    # After "restart", same store → A still ≠ B.
    connections2 = ConnectionService(store=store)
    conn2, _, _ = connections2.resolve_wire(
        provider="openai-compatible",
        connection_id=conn_a.id,
        profile_id=profile.id,
    )
    assert conn2 is not None
    assert conn2.base_url == "https://endpoint-a.example/v1"
    assert connections2.get(conn_b.id).base_url == "https://endpoint-b.example/v1"


def test_connections_survive_restart_via_store():
    store = MemoryConnectionStore()
    box = SecretBox()
    s1 = ConnectionService(store=store, box=box)
    profile = uuid4()
    c = s1.add(
        kind="openai-compatible",
        label="Persisted",
        api_key="sk-persist",
        base_url="https://keep.example/v1",
        models=["m1"],
        profile_id=profile,
    )
    cid = c.id
    # Simulate process restart: new service, same durable store + same fernet key.
    s2 = ConnectionService(store=store, box=box)
    assert len(s2.list(profile_id=profile)) == 1
    loaded = s2.get(cid)
    assert loaded.label == "Persisted"
    assert loaded.base_url == "https://keep.example/v1"
    assert s2.reveal_secret(cid) == "sk-persist"
    # Routing after restart still resolves by connection_id.
    conn, kind, model = s2.resolve_wire(
        provider="openai-compatible",
        model="m1",
        connection_id=cid,
        profile_id=profile,
    )
    assert conn is not None and conn.id == cid
    assert kind == "openai-compatible"
    assert model == "m1"


def test_zero_and_one_connection():
    z = ConnectionService()
    assert z.list(include_disabled=False) == []
    one = ConnectionService()
    c = one.add(kind="openai", label="Only", api_key="k", models=["gpt-4o"])
    assert len(one.list(include_disabled=False)) == 1
    assert one.list()[0].id == c.id


def test_owner_acl_blocks_other_profile():
    svc = ConnectionService()
    owner = uuid4()
    other = uuid4()
    c = svc.add(kind="openai", label="Mine", api_key="k", models=["gpt-4o"], profile_id=owner)
    try:
        svc.require_owner(c.id, profile_id=other)
        assert False, "expected IsolationError"
    except IsolationError:
        pass
    try:
        svc.replace(c.id, label="hack", actor=other)
        assert False, "expected IsolationError"
    except IsolationError:
        pass
    updated = svc.replace(c.id, label="ok", actor=owner)
    assert updated.label == "ok"
    rev_before = int(updated.revision)
    renewed = svc.renew_key(c.id, "sk-new", actor=owner)
    assert renewed.inference_ok is False
    assert renewed.revision == rev_before + 1


def test_effective_capabilities_intersect_verified():
    svc = ConnectionService()
    c = svc.add(kind="anthropic", label="A", api_key="k", models=["claude-sonnet-4-5"])
    declared = {
        "streaming": True,
        "tools": True,
        "structured_json": True,
        "vision": True,
        "cache_prefix": True,
        "context_tokens": 200_000,
    }
    before = effective_capabilities(c, declared=declared)
    assert before["source"] == "declared"
    svc.mark_inference(
        c.id,
        ok=True,
        capabilities={
            "streaming": True,
            "tools": False,
            "structured_json": True,
            "vision": False,
            "cache_prefix": True,
            "context_tokens": 100_000,
        },
    )
    c2 = svc.get(c.id)
    after = effective_capabilities(c2, declared=declared)
    assert after["source"] == "verified"
    assert after["tools"] is False
    assert after["vision"] is False
    assert after["context_tokens"] == 100_000


def test_anthropic_cache_prefix_system_blocks():
    system, _msgs = _to_anthropic_messages(
        [{"role": "system", "content": "stable policy"}, {"role": "user", "content": "hi"}],
        cache_prefix=True,
    )
    assert isinstance(system, list)
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert "stable policy" in system[0]["text"]

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(json.loads(request.content.decode()))
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        )

    prov = AnthropicProvider(
        pack=anthropic_pack(model="claude-sonnet-4-5"),
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0),
    )
    from double_miroir.adapters.providers.base import CompletionRequest

    prov.complete(
        CompletionRequest(messages=[{"role": "system", "content": "p"}, {"role": "user", "content": "u"}])
    )
    assert isinstance(seen.get("system"), list)
    assert seen["system"][0].get("cache_control") == {"type": "ephemeral"}


def test_stream_lock_no_double_inference():
    gateway = ProviderGateway(register_http=False)
    svc = ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="lock@ex.com", display_name="L")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="once",
        provider="mock-alpha",
        start_executor=False,
    )
    # First advance consumes the run; second pass is journal-only (no re-inference).
    events1 = list(svc.stream_run(run.id))
    assert events1
    assert svc.get_run(run.id).state is RunState.COMPLETE
    events2 = list(svc.stream_run(run.id))
    # Terminal re-entry must not start a new model stream.
    assert not any(e.event_type == "token" and (e.payload or {}).get("text") for e in events2)
