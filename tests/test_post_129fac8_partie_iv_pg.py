"""Partie IV §12 — bootstrap_profile durable sous PostgreSQL.

Cause historique : WorkspaceStore créait account/profile en RAM seulement ;
create_conversation persistait en PG → conversations_profile_id_fkey.
"""

from __future__ import annotations

from collections import Counter
from uuid import uuid4

from helpers_ci import require_database_url

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.compose import compose_service


def test_bootstrap_profile_persists_under_postgres():
    dsn = require_database_url()
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    svc = compose_service(database_url=dsn, gateway=gateway)
    assert svc.persistence["mode"] == "postgres"

    email = f"piv-{uuid4().hex[:8]}@ex.com"
    profile, account_id = svc.bootstrap_profile(email=email, display_name="PIV")
    # Round-trip via durable store (not just process cache).
    loaded = svc.workspace.chat_store.get_profile(profile.id)
    assert loaded is not None
    assert loaded.id == profile.id
    account = svc.workspace.chat_store.get_account(account_id)
    assert account is not None
    assert account.email == email

    conv = svc.create_conversation(profile_id=profile.id, title="piv")
    assert conv.profile_id == profile.id
    again = svc.workspace.chat_store.get_conversation(conv.id)
    assert again is not None


def test_cout_witness_under_postgres_keeps_cost_assertions():
    """Même témoin §8/§12 sous compose PG — assertions coût/extract/compaction."""
    dsn = require_database_url()
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    svc = compose_service(database_url=dsn, gateway=gateway)

    profile, _ = svc.bootstrap_profile(
        email=f"cout-pg-{uuid4().hex[:6]}@ex.com", display_name="CPG"
    )
    conv = svc.create_conversation(profile_id=profile.id)
    for i in range(8):
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=f"tour banal pg {i}",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))

    counts = Counter(r.phase for r in svc.call_port.records())
    main = counts.get("main", 0)
    extract = counts.get("extract", 0)
    compact = counts.get("compaction", 0)
    assert main == 8
    assert extract == 0
    assert compact <= 1
    assert (main, extract, compact) != (8, 8, 2)
    summary = svc.call_port.summary()
    assert summary["main_calls"] == 8
    assert "cost_usd_total" in summary



def test_research_and_evidence_survive_new_postgres_composition():
    from double_miroir.domain.entities import Source, SourceSpan, WorkerKind, WorkerStatus
    dsn = require_database_url()
    svc = compose_service(database_url=dsn, gateway=ProviderGateway(register_http=False))
    owner, project = uuid4(), uuid4()
    job = svc.tools.research.workers.create(kind=WorkerKind.RESEARCH, goal="durable witness",
                                            profile_id=owner, project_id=project)
    source = Source(uri="https://example.test/receipt", profile_id=owner, project_id=project)
    span = SourceSpan(source_id=source.id, start=0, end=13, text="Durable proof")
    entry = svc.tools.evidence.record(source=source, span=span, run_id=uuid4(),
                                      tool_name="research.deep")
    cp = svc.tools.research.workers.checkpoint(job.id, working_memory={
        "plan_offset": 1, "evidence_ids": [str(entry.id)], "seen_uris": [source.uri]},
        cost_usd_used=0.01, steps_used=1)
    again = compose_service(database_url=dsn, gateway=ProviderGateway(register_http=False))
    resumed = again.tools.research.workers.resume(job.id)
    assert resumed.status is WorkerStatus.RUNNING
    assert resumed.working_memory["plan_offset"] == 1
    assert resumed.cost_usd_used == 0.01
    assert again.tools.research.workers.latest_checkpoint(job.id).id == cp.id
    assert again.tools.evidence.get_span(span.id).text == "Durable proof"
    assert again.tools.evidence.get_source(source.id).profile_id == owner
    assert again.tools.evidence.list_entries(run_id=entry.run_id)[0].id == entry.id



def test_local_neural_index_survives_restart_and_forget(monkeypatch):
    from double_miroir.app.embeddings import service as module
    from double_miroir.app.embeddings.service import EmbeddingResult
    from double_miroir.domain.entities import MemoryKind, PreferenceOrigin
    def fake(text):
        vec = [1.0,0.0] if "automobile" in text or "véhicule" in text else [0.0,1.0]
        return EmbeddingResult(id=str(uuid4()), provider="local-semantic",
                               model="pg-fixture-v1", embedding=vec, dims=2)
    monkeypatch.setenv("DM_MEMORY_MODEL_PATH", "/test-double")
    monkeypatch.setattr(module, "_local_semantic", fake)
    dsn = require_database_url()
    svc = compose_service(database_url=dsn, gateway=ProviderGateway(register_http=False))
    profile, _ = svc.bootstrap_profile(email=f"memory-pg-{uuid4()}@ex.com", display_name="Memory")
    item = svc.memory.write(actor=profile.id, profile_id=profile.id,
        kind=MemoryKind.SEMANTIC, content="automobile électrique",
        subject_key="transport", preference_origin=PreferenceOrigin.EXPLICIT).item
    again = compose_service(database_url=dsn, gateway=ProviderGateway(register_http=False))
    assert again.memory.search(actor=profile.id, profile_id=profile.id, query="véhicule")[0].id == item.id
    again.memory.forget(item.id, actor=profile.id)
    assert svc.memory.search(actor=profile.id, profile_id=profile.id, query="véhicule") == []
    assert not svc.memory.historical_recall_allowed(profile.id)
