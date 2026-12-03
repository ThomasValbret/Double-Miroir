"""Partie II §8 — coût / compaction / cache (recette compose_service défaut).

Témoin de référence (8e42365 / rail #23) avec config compose par défaut :
8 tours ordinaires → 8 main + 8 extract + 2 compaction = 18.

Attendu après correction :
- pas d'extraction sans signal durable ;
- pas de compaction sans pression + suffixe utile ;
- titre local une fois ; suggestions off ; rewrite seulement si désambiguïsation.
"""

from __future__ import annotations

from collections import Counter

from double_miroir.adapters.providers.anthropic import _to_anthropic_messages
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.compose import compose_service
from double_miroir.app.conversation.compaction import (
    pending_compaction_ids,
    useful_compaction_delta,
)
from double_miroir.app.conversation.intake import needs_disambiguation
from double_miroir.app.conversation.memory_async import has_durable_memory_signal
from double_miroir.app.telemetry.call_port import CallPort, stable_prefix_fingerprint
from double_miroir.domain.entities import Message, MessageRole
from uuid import uuid4


def _default_svc():
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    return compose_service(gateway=gateway)


def _phase_counts(svc) -> Counter:
    return Counter(r.phase for r in svc.call_port.records())


def test_witness_eight_ordinary_turns_no_blind_extract_or_empty_suffix():
    """8 tours banals sous compose_service : plus le contre-exemple 8+8+2."""
    svc = _default_svc()
    assert svc.inference.enable_async_memory is True
    assert svc.inference.enable_compaction is True
    assert svc.inference.local_title is True
    assert svc.inference.enable_suggestions is False
    assert svc.inference.enable_rewrite is False

    profile, _ = svc.bootstrap_profile(email="cout8@ex.com", display_name="C8")
    conv = svc.create_conversation(profile_id=profile.id)
    for i in range(8):
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=f"tour banal {i}",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))

    counts = _phase_counts(svc)
    main = counts.get("main", 0)
    extract = counts.get("extract", 0)
    compact = counts.get("compaction", 0)
    # Contre-exemple de référence : 8+8+2. Après fix : 8 main, 0 extract,
    # compaction seulement si pression + suffixe utile (≤1 sur 8 tours).
    assert main == 8
    assert extract == 0
    assert compact <= 1
    assert (main, extract, compact) != (8, 8, 2)
    assert main + extract + compact < 18

    # Titre local une seule fois (persisté sur le fil).
    conv2 = svc.workspace.get_conversation(conv.id, actor=profile.id)
    assert (conv2.title or "").strip()
    summary = svc.call_port.summary()
    assert summary["main_calls"] == 8
    assert summary["aux_calls"] == compact  # extracts skipped
    assert "cost_usd_total" in summary


def test_memory_game_extracts_only_on_durable_signal():
    svc = _default_svc()
    profile, _ = svc.bootstrap_profile(email="memgame@ex.com", display_name="MG")
    conv = svc.create_conversation(profile_id=profile.id)

    run_a, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="salut, on parle de la météo",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run_a.id))
    assert not has_durable_memory_signal("salut, on parle de la météo")
    assert _phase_counts(svc).get("extract", 0) == 0

    run_b, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Souviens-toi : mon thème est sombre",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run_b.id))
    assert has_durable_memory_signal("Souviens-toi : mon thème est sombre")
    assert _phase_counts(svc).get("extract", 0) == 1
    working = svc.orchestrator.working_memory(run_b.id)
    assert working.get("postprocess", {}).get("memory_extract_skipped") is False


def test_long_thread_compacts_under_pressure_with_useful_suffix():
    svc = _default_svc()
    # Force a low trigger so the long-thread case is cheap in CI.
    object.__setattr__(svc.inference, "compaction_trigger_turns", 6)
    object.__setattr__(svc.inference, "recent_turns_keep", 2)
    object.__setattr__(svc.inference, "compaction_min_delta", 2)

    profile, _ = svc.bootstrap_profile(email="long@ex.com", display_name="L")
    conv = svc.create_conversation(profile_id=profile.id)
    for i in range(10):
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=f"fil long contrainte exacte L{i} détail utile",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))

    compact = _phase_counts(svc).get("compaction", 0)
    assert compact >= 1
    # Idempotence : rejouer le même fingerprint ne doit pas recompter.
    before = compact
    # Drain a turn that should hit exact checkpoint match (no new useful suffix).
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping court",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    # Either exact match (no pending) or a skipped tiny delta.
    pending = working.get("compaction_pending_old_ids") or []
    if working.get("compaction_exact_match"):
        assert pending == []
    after = _phase_counts(svc).get("compaction", 0)
    # At most one extra compaction if a useful suffix appeared.
    assert after - before <= 1


def test_rewrite_only_when_disambiguation_needed():
    cid = uuid4()
    pid = uuid4()
    history = [
        Message(
            id=uuid4(),
            conversation_id=cid,
            profile_id=pid,
            role=MessageRole.USER,
            content="Parle-moi du projet Apollo",
        )
    ]
    assert needs_disambiguation("et ça ?", history) is True
    assert needs_disambiguation("Quelle est la capitale de la France ?", history) is False


def test_pending_compaction_skips_empty_suffix():
    cid = uuid4()
    pid = uuid4()
    old = [
        Message(
            id=uuid4(),
            conversation_id=cid,
            profile_id=pid,
            role=MessageRole.USER,
            content=f"m{i}",
        )
        for i in range(4)
    ]
    assert (
        pending_compaction_ids(
            old_messages=old,
            prefix_ok=True,
            exact_match=True,
            delta_ids=[],
            recent_keep=2,
            min_delta=2,
        )
        == []
    )
    assert useful_compaction_delta(["a"], recent_keep=4, min_delta=2) is False
    assert useful_compaction_delta(["a", "b"], recent_keep=4, min_delta=2) is True
    full = pending_compaction_ids(
        old_messages=old,
        prefix_ok=False,
        exact_match=False,
        delta_ids=[],
        recent_keep=2,
    )
    assert len(full) == 4


def test_stable_prefix_fingerprint_excludes_variable_layers():
    base = [
        {"role": "system", "layer": "platform", "content": "POLICY"},
        {"role": "system", "layer": "tools", "content": "tools"},
    ]
    a = stable_prefix_fingerprint(
        [*base, {"role": "system", "layer": "memory", "content": "pref A"}]
    )
    b = stable_prefix_fingerprint(
        [*base, {"role": "system", "layer": "memory", "content": "pref B"}]
    )
    c = stable_prefix_fingerprint(
        [*base, {"role": "user", "layer": "current", "content": "hi"}]
    )
    assert a == b == c


def test_anthropic_cache_control_on_stable_prefix_only():
    system, _ = _to_anthropic_messages(
        [
            {"role": "system", "layer": "platform", "content": "stable policy"},
            {"role": "system", "layer": "memory", "content": "variable memory blob"},
            {"role": "user", "layer": "current", "content": "hi"},
        ],
        cache_prefix=True,
    )
    assert isinstance(system, list)
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert "stable policy" in system[0]["text"]
    assert "variable memory" not in system[0]["text"]
    assert len(system) == 2
    assert "variable memory" in system[1]["text"]
    assert "cache_control" not in system[1]


def test_call_port_counts_errors_retries_and_budget():
    port = CallPort()
    port.record_embedding(provider="local", model="hash-64", stub=True, dims=64)
    # Simulate a failed aux + retry bookkeeping via direct records.
    from double_miroir.app.telemetry.call_port import CallRecord

    port._accumulate(
        CallRecord(
            phase="extract",
            provider="mock",
            model="m",
            kind="aux",
            ok=False,
            error="boom",
            cost_usd=0.01,
        )
    )
    port._accumulate(
        CallRecord(
            phase="extract",
            provider="mock",
            model="m",
            kind="retry",
            attempt=2,
            ok=True,
            cost_usd=0.02,
        )
    )
    summary = port.summary()
    assert summary["embedding_calls"] == 1
    assert summary["error_calls"] >= 1
    assert summary["retry_calls"] >= 1
    assert abs(summary["cost_usd_total"] - 0.03) < 1e-9
