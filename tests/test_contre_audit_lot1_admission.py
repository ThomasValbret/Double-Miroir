"""Contre-audit lot 1 — admission commune + connexions UI sans bootstrap.

Prérequis transport (Partie IV §13) : endpoints A/B sur 127.0.0.1 échouent si un
HTTP(S)_PROXY hérité capture la boucle locale. Isoler avec NO_PROXY=127.0.0.1,localhost
et proxies vides (voir job CI `transport` + conftest soft-default).
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from uuid import uuid4

import httpx
import pytest

from double_miroir.adapters.persistence.connection_store import MemoryConnectionStore
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_compatible_pack
from double_miroir.app.connections import ConnectionService, SecretBox, effective_capabilities
from double_miroir.app.connections.materialize import connection_alias, sync_connection_to_gateway
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.domain.errors import DomainError
from double_miroir.domain.states import RunState


def _sse(tag: str) -> bytes:
    return (
        f'data: {{"choices":[{{"delta":{{"content":"{tag}"}}}}]}}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    ).encode()


class _LoopbackHandler(BaseHTTPRequestHandler):
    tag = "X"
    hits: list[str]

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        _ = self.rfile.read(length)
        type(self).hits.append(self.tag)
        body = _sse(self.tag)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:  # noqa: D401
        return


def _start_loopback(tag: str) -> tuple[HTTPServer, str, type]:
    class H(_LoopbackHandler):
        pass

    H.tag = tag
    H.hits = []
    server = HTTPServer(("127.0.0.1", 0), H)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}/v1", H


def _svc(*, store=None, gateway=None) -> ConversationService:
    return ConversationService(
        gateway=gateway or ProviderGateway(register_http=False),
        connections=ConnectionService(store=store or MemoryConnectionStore()),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )


def test_ui_only_single_connection_without_bootstrap():
    """Une seule connexion UI suffit — aucun env openai-compatible requis."""
    server, base, handler = _start_loopback("A")
    try:
        gateway = ProviderGateway(register_http=False)
        assert not gateway.is_available("openai-compatible")
        svc = _svc(gateway=gateway)
        profile, _ = svc.bootstrap_profile(email="one@ex.com", display_name="One")
        conn = svc.connections.add(
            kind="openai-compatible",
            label="Only",
            api_key="key-a",
            base_url=base,
            models=["fixture-large"],
            profile_id=profile.id,
        )
        # Kind slot empty on purpose — materialize by connection_id alone.
        conv = svc.create_conversation(profile_id=profile.id)
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="ping",
            provider="openai-compatible",
            model="fixture-large",
            connection_id=conn.id,
            start_executor=False,
        )
        list(svc.stream_run(run.id))
        assert handler.hits == ["A"]
        assert svc.get_run(run.id).state is RunState.COMPLETE
        working = svc.orchestrator.working_memory(run.id)
        assert working["gateway_bind_key"] == connection_alias(conn.id)
        assert working["endpoint"].startswith("http://127.0.0.1")
    finally:
        server.shutdown()


def test_recipe_a_then_b_restart_disable_no_residual(monkeypatch):
    """A puis B sur boucle locale, redémarrage store, désactivation sans résidu."""
    # Isolate from inherited corporate proxies (witness: A/B failed then passed direct).
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")

    srv_a, base_a, ha = _start_loopback("A")
    srv_b, base_b, hb = _start_loopback("B")
    store = MemoryConnectionStore()
    box = SecretBox()
    try:
        gateway = ProviderGateway(register_http=False)
        assert not gateway.is_available("openai-compatible")
        connections = ConnectionService(store=store, box=box)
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
        conn_a = connections.add(
            kind="openai-compatible",
            label="A",
            api_key="key-a",
            base_url=base_a,
            models=["fixture-large"],
            profile_id=profile.id,
        )
        conn_b = connections.add(
            kind="openai-compatible",
            label="B",
            api_key="key-b",
            base_url=base_b,
            models=["fixture-large"],
            profile_id=profile.id,
        )
        # Sync aliases only — kind slot stays empty with two same-kind connections.
        for c in (conn_a, conn_b):
            sync_connection_to_gateway(gateway, connections, c)
        assert not gateway.is_available("openai-compatible")

        conv = svc.create_conversation(profile_id=profile.id)
        run_a, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="ping A",
            provider="openai-compatible",
            model="fixture-large",
            connection_id=conn_a.id,
            start_executor=False,
        )
        list(svc.stream_run(run_a.id))
        assert ha.hits == ["A"]
        assert hb.hits == []

        run_b, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="ping B",
            provider="openai-compatible",
            model="fixture-large",
            connection_id=conn_b.id,
            start_executor=False,
        )
        list(svc.stream_run(run_b.id))
        assert ha.hits == ["A"]
        assert hb.hits == ["B"]

        # Ambiguity without connection_id must refuse before write.
        before = len(svc.list_messages(conv.id, actor=profile.id))
        with pytest.raises(DomainError, match="plusieurs connexions"):
            svc.send_message(
                conversation_id=conv.id,
                actor=profile.id,
                content="ambiguous",
                provider="openai-compatible",
                model="fixture-large",
                start_executor=False,
            )
        assert len(svc.list_messages(conv.id, actor=profile.id)) == before

        # Restart: new service + gateway, same durable connection store + key.
        gateway2 = ProviderGateway(register_http=False)
        connections2 = ConnectionService(store=store, box=box)
        svc2 = ConversationService(
            gateway=gateway2,
            connections=connections2,
            inference=ChatInferenceConfig(
                enable_intake_aux=False,
                enable_rewrite=False,
                enable_compaction=False,
                enable_async_memory=False,
                enable_async_postprocess=False,
            ),
        )
        profile2, _ = svc2.bootstrap_profile(email="ab-re@ex.com", display_name="AB2")
        # Re-home durable rows to the new process profile (stand-in for shared PG auth).
        for cid in (conn_a.id, conn_b.id):
            row = connections2.get(cid)
            row.profile_id = profile2.id
            connections2._put(row)  # noqa: SLF001
            sync_connection_to_gateway(gateway2, connections2, row)
        assert connections2.get(conn_a.id).base_url == base_a
        assert connections2.get(conn_b.id).base_url == base_b
        conv2 = svc2.create_conversation(profile_id=profile2.id)
        ha.hits.clear()
        hb.hits.clear()
        run_a2, _ = svc2.send_message(
            conversation_id=conv2.id,
            actor=profile2.id,
            content="ping A again",
            provider="openai-compatible",
            model="fixture-large",
            connection_id=conn_a.id,
            start_executor=False,
        )
        list(svc2.stream_run(run_a2.id))
        assert ha.hits == ["A"]
        assert hb.hits == []

        # Disable A → refuse without residual message / orphan run.
        connections2.disable(conn_a.id, actor=profile2.id)
        before2 = len(svc2.list_messages(conv2.id, actor=profile2.id))
        with pytest.raises(DomainError, match="désactivée|unavailable|unknown"):
            svc2.send_message(
                conversation_id=conv2.id,
                actor=profile2.id,
                content="should fail",
                provider="openai-compatible",
                model="fixture-large",
                connection_id=conn_a.id,
                start_executor=False,
            )
        assert len(svc2.list_messages(conv2.id, actor=profile2.id)) == before2
    finally:
        srv_a.shutdown()
        srv_b.shutdown()


def test_unknown_provider_still_no_orphan_after_admission_reorder():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="orphan@ex.com", display_name="O")
    conv = svc.create_conversation(profile_id=profile.id)
    with pytest.raises(DomainError, match="unknown provider|unavailable"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="hello",
            provider="does-not-exist",
        )
    assert svc.list_messages(conv.id, actor=profile.id) == []


def test_probe_scoped_capabilities_do_not_qualify_vision_from_text():
    svc = ConnectionService()
    c = svc.add(
        kind="openai-compatible",
        label="P",
        api_key="k",
        base_url="http://127.0.0.1:9/v1",
        models=["m1", "m2"],
    )
    declared = {
        "streaming": True,
        "tools": True,
        "structured_json": True,
        "vision": True,
        "cache_prefix": False,
        "context_tokens": 8192,
    }
    svc.mark_inference(
        c.id,
        ok=True,
        capabilities={
            "streaming": True,
            "tools": False,
            "structured_json": True,
            "vision": False,
            "cache_prefix": False,
            "context_tokens": 4096,
        },
        model="m1",
        probe_kind="text_inference",
    )
    c2 = svc.get(c.id)
    assert "probes" in c2.verified_capabilities
    m1 = effective_capabilities(c2, declared=declared, model="m1", endpoint=c.base_url)
    assert m1["source"] == "verified"
    assert m1["tools"] is False
    assert m1["vision"] is False
    assert m1["probe_kind"] == "text_inference"
    # Other model without its own probe stays declared (text OK ≠ vision OK).
    m2 = effective_capabilities(c2, declared=declared, model="m2", endpoint=c.base_url)
    assert m2["source"] == "declared"
    assert m2["vision"] is True  # declared only — not verified


def test_storage_failure_surfaces():
    class BoomStore(MemoryConnectionStore):
        def upsert(self, conn):  # type: ignore[no-untyped-def]
            raise RuntimeError("disk full")

    svc = ConnectionService(store=BoomStore())
    with pytest.raises(DomainError, match="échec persistance"):
        svc.add(kind="openai", label="X", api_key="k", models=["gpt-4o"])


def test_idempotency_fingerprint_includes_connection():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=_sse("Z"))

    store = MemoryConnectionStore()
    connections = ConnectionService(store=store)
    gateway = ProviderGateway(register_http=False)
    owner = uuid4()
    conn = connections.add(
        kind="openai-compatible",
        label="Z",
        api_key="k",
        base_url="https://z.example/v1",
        models=["m"],
        profile_id=owner,
    )
    import double_miroir.app.connections.materialize as mat

    def _mat(conns, c, *, model=""):
        return OpenAICompatibleProvider(
            pack=openai_compatible_pack(model=model or "m"),
            base_url=c.base_url,
            api_key=conns.reveal_secret(c.id),
            client=httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0),
        )

    # Patch materialize for mock transport.
    original = mat.materialize_provider
    mat.materialize_provider = _mat  # type: ignore[assignment]
    try:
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
        profile, _ = svc.bootstrap_profile(email="idem@ex.com", display_name="I")
        connections._items[conn.id].profile_id = profile.id  # noqa: SLF001
        store.upsert(connections.get(conn.id))
        conv = svc.create_conversation(profile_id=profile.id)
        key = "idem-conn-1"
        run1, msg1 = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="same",
            provider="openai-compatible",
            model="m",
            connection_id=conn.id,
            idempotency_key=key,
            start_executor=False,
        )
        run2, msg2 = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="same",
            provider="openai-compatible",
            model="m",
            connection_id=conn.id,
            idempotency_key=key,
            start_executor=False,
        )
        assert run1.id == run2.id
        assert msg1.id == msg2.id
        with pytest.raises(DomainError, match="idempotency"):
            svc.send_message(
                conversation_id=conv.id,
                actor=profile.id,
                content="same",
                provider="openai-compatible",
                model="m-other",
                connection_id=conn.id,
                idempotency_key=key,
                start_executor=False,
            )
    finally:
        mat.materialize_provider = original  # type: ignore[assignment]
