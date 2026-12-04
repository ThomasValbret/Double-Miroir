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
