"""Lot 2 — connexions facultatives, modèle/effort, secrets, test inférence."""

from __future__ import annotations

import httpx
from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.adapters.providers.base import CompletionRequest, CompletionResult
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.model_bind import bind_provider_model, pack_with_model
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_pack
from double_miroir.adapters.providers.required import require_production_ready, status_for
from double_miroir.app.connections import ConnectionService, SecretBox
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.domain.entities import MessageRole
from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.states import RunState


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
    connections = ConnectionService()
    connections.add(
        kind="openai",
        label="OA",
        api_key="k",
        models=["gpt-4o", "gpt-4o-mini"],
    )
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
    # Start with mock-alpha then switch to mock-beta (distinct dialects/names).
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
    # Third dialect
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
