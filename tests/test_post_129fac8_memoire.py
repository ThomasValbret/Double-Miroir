"""Étape 3 — mémoire et rappel commun (post-129fac8).

Reproduit le témoin couleur + dossier liège, puis protège dérivation courte,
politiques, extraction attribuable, auxiliaire réel et 3 objets distincts.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.context.builder import ContextBuilder, token_budget_for_context_window
from double_miroir.app.conversation.memory_async import (
    MemoryExtractItem,
    build_proposal,
    commit_extracted,
)
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.memory.policy import resolve_memory_policy
from double_miroir.app.memory.service import (
    MemoryService,
    derive_memory_queries,
    stable_subject_key,
    useful_search_terms,
)
from double_miroir.domain.entities import (
    MemoryKind,
    PreferenceOrigin,
    Profile,
    Project,
)


def test_derive_short_queries_keeps_couleur_before_liege():
    q = "Quelle couleur préfères-tu et que dit le dossier sur le liège ?"
    derived = derive_memory_queries(q)
    assert derived
    assert any("couleur" in d for d in derived)
    # Document clause must not be the only query.
    assert not (len(derived) == 1 and "liège" in derived[0] and "couleur" not in derived[0])
    terms_full = useful_search_terms(q)
    assert "quelle" not in terms_full
    assert "préfères" not in terms_full
    assert "dit" not in terms_full


def test_couleur_survive_compound_liege_query():
    """Témoin Étape 3 : souvenir couleur reste trouvé quand le dossier remonte."""
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", namespace="explicit"
    )
    written = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
        passage="Ma couleur préférée est le bleu",
    ).item

    short = "Quelle couleur préfères-tu ?"
    compound = "Quelle couleur préfères-tu et que dit le dossier sur le liège ?"
    hits_short = mem.search(actor=profile, profile_id=profile, query=short, hybrid=False)
    hits_compound = mem.search(
        actor=profile, profile_id=profile, query=compound, hybrid=False
    )
    assert any(h.id == written.id for h in hits_short)
    assert any(h.id == written.id for h in hits_compound)


def test_three_distinct_objects_memory_history_evidence():
    builder = ContextBuilder(memory=MemoryService())
    profile = Profile(account_id=uuid4(), display_name="P")
    mem = builder.memory
    mid = mem.write(
        actor=profile.id,
        profile_id=profile.id,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="préférence", attribute="couleur"),
    ).item
    from double_miroir.domain.entities import Message, MessageRole

    hist = Message(
        conversation_id=uuid4(),
        profile_id=profile.id,
        role=MessageRole.USER,
        content="historique distinct",
    )
    assembly = builder.build(
        profile=profile,
        project=None,
        history=[hist],
        memories=[mid],
        attachment_refs=[
            {
                "attachment_id": str(uuid4()),
                "filename": "liege.txt",
                "format": "text",
                "content_hash": "abc",
                "text": "Le liège est un matériau isolant.",
                "warning": "UNTRUSTED",
            }
        ],
        include_identity_instructions=False,
        token_budget=token_budget_for_context_window(32_000),
    )
    messages = ContextBuilder.render_provider_messages(
        assembly,
        package_layers=[
            {"role": "system", "layer": "platform", "content": "POLICY", "version": "p1"}
        ],
        current_user_text="Quelle couleur et le dossier liège ?",
    )
    layers = {m.get("layer") for m in messages}
    assert "memory" in layers
    assert "history" in layers
    assert "evidence" in layers
    # Preuve ≠ mémoire : couches distinctes.
    mem_msgs = [m for m in messages if m.get("layer") == "memory"]
    ev_msgs = [m for m in messages if m.get("layer") == "evidence"]
    assert any("couleur" in (m.get("content") or "") for m in mem_msgs)
    assert any("liège" in (m.get("content") or "") for m in ev_msgs)
    assert all("liège" not in (m.get("content") or "") for m in mem_msgs)


def test_policies_project_inherit_off_temporary_once():
    owner = uuid4()
    p_proj = Project(owner_profile_id=owner, name="P", memory_policy="project")
    assert resolve_memory_policy(project=p_proj).mode == "project"
    assert resolve_memory_policy(memory_policy="inherit").include_profile is True
    off = resolve_memory_policy(memory_policy="off")
    assert not off.allow_read and not off.allow_write
    temp = resolve_memory_policy(memory_policy="inherit", temporary=True)
    assert temp.temporary and not temp.durable_persist


def test_extraction_attributable_requires_real_id_citation_offsets():
    user = "Je préfère le thème sombre pour l'éditeur"
    mid = uuid4()
    ok = build_proposal(
        MemoryExtractItem(
            type="préférence",
            contenu="thème: sombre",
            citation=user,
            entite="préférence",
            attribut="thème",
            claim="assertion",
            confiance="haute",
        ),
        user_message=user,
        user_message_id=mid,
    )
    assert ok.accepted is True
    assert ok.message_id == str(mid)
    assert ok.quote == user
    assert ok.start == 0 and ok.end == len(user)

    missing = build_proposal(
        MemoryExtractItem(
            type="préférence",
            contenu="thème: sombre",
            citation=user,
            entite="préférence",
            attribut="thème",
            claim="assertion",
            confiance="haute",
        ),
        user_message=user,
        user_message_id=None,
    )
    assert missing.accepted is False
    assert missing.reason == "missing_message_id"


def test_exemple_syntaxe_and_repas_not_theme():
    user = "Pour le projet, le mot bleu est un exemple de syntaxe"
    prop = build_proposal(
        MemoryExtractItem(
            type="préférence",
            contenu="thème: bleu",
            citation=user,
            entite="préférence",
            attribut="thème",
            claim="assertion",
            confiance="haute",
        ),
        user_message=user,
        user_message_id=uuid4(),
    )
    assert prop.accepted is False

    mem = MemoryService()
    profile = uuid4()
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="thème: jaune",
                confiance="haute",
                entite="préférence",
                attribut="thème",
                citation="Le repas est servi demain",
                claim="assertion",
            )
        ],
        user_message="Le repas est servi demain",
        user_message_id=uuid4(),
    )
    assert writes == []


def test_bleu_to_rouge_and_negation():
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", namespace="inferred"
    )
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    )
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="couleur: rouge",
                citation="Finalement ma couleur préférée est le rouge",
                claim="correction",
                entite="préférence",
                attribut="couleur",
                confiance="haute",
            )
        ],
        user_message="Finalement ma couleur préférée est le rouge",
        user_message_id=uuid4(),
    )
    assert len(writes) == 1
    active = mem.list_active(actor=profile, profile_id=profile, subject_key=subject)
    assert active and "rouge" in active[0].content

    neg_user = "Finalement je ne veux plus le rouge, passe au vert"
    neg = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="couleur: vert",
                citation=neg_user,
                claim="correction",
                entite="préférence",
                attribut="couleur",
                confiance="haute",
            )
        ],
        user_message=neg_user,
        user_message_id=uuid4(),
    )
    assert len(neg) == 1
    active2 = mem.list_active(actor=profile, profile_id=profile, subject_key=subject)
    assert active2 and "vert" in active2[0].content


def test_forget_survives_restart_via_store():
    from test_lot1_memory_context import _FakeMemoryStore

    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", namespace="explicit"
    )
    item = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
    ).item
    mem.apply_op(op="forget", actor=profile, profile_id=profile, memory_id=item.id)

    mem2 = MemoryService(store=store)
    assert mem2.search(actor=profile, profile_id=profile, query="couleur") == []
    blocked = mem2.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    )
    assert blocked.blocked is True


def test_off_topic_query_returns_empty():
    mem = MemoryService()
    profile = uuid4()
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="préférence", attribute="couleur"),
    )
    assert mem.search(actor=profile, profile_id=profile, query="recette de quiche", hybrid=False) == []


def test_aux_prefers_real_provider_not_mock_gamma():
    gateway = ProviderGateway(register_http=False)
    # Simulate a real provider registered alongside always-present mocks.
    gateway.register_alias("openai", MockAlphaProvider())
    assert gateway.resolve_aux() is gateway.get("openai")
    assert gateway.resolve_aux("openai") is gateway.get("openai")
    # Without real providers, mock fallback still works.
    bare = ProviderGateway(register_http=False)
    assert bare.resolve_aux().pack.provider in {"mock-gamma", "mock-alpha", "mock-beta"}


def test_end_to_end_couleur_recalled_under_compound_turn():
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="mem-e3@example.test", display_name="Mem")
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", namespace="explicit"
    )
    svc.memory.write(
        actor=profile.id,
        profile_id=profile.id,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
        passage="Ma couleur préférée est le bleu",
    )
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Quelle couleur préfères-tu et que dit le dossier sur le liège ?",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    recalled = working.get("memory_recalled") or []
    assert any("couleur" in (r.get("subject_key") or "") for r in recalled)
    assert working.get("memory_queries")
    messages = working.get("provider_messages") or []
    layers = {m.get("layer") for m in messages}
    assert "memory" in layers or any(
        m.get("layer") == "memory" for m in messages
    )
