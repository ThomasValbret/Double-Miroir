"""Contre-audit lot 4 — mémoire policy, citation complète, oubli+alias, compaction."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.adapters.persistence.compaction_store import InMemoryCompactionStore
from double_miroir.app.conversation.compaction import _history_fingerprint, split_history
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.memory_async import (
    MemoryExtractItem,
    build_proposal,
    commit_extracted,
)
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.memory.policy import resolve_memory_policy
from double_miroir.app.memory.service import (
    MemoryService,
    stable_subject_key,
    subject_aliases,
)
from double_miroir.domain.entities import (
    MemoryKind,
    MemoryStatus,
    Message,
    MessageRole,
    PreferenceOrigin,
    Project,
)
from double_miroir.domain.states import RunState


def _svc(**kwargs) -> ConversationService:
    return ConversationService(
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=True,
            enable_async_memory=False,
            enable_async_postprocess=False,
            compaction_trigger_turns=4,
            recent_turns_keep=2,
            compaction_after_commit=True,
        ),
        **kwargs,
    )


def test_bleu_example_rejected_isolated_value():
    """« bleu » dans un exemple ne devient pas une préférence active."""
    mem = MemoryService()
    profile = uuid4()
    user = "Pour le projet, le mot bleu est un exemple de syntaxe"
    items = [
        MemoryExtractItem(
            type="préférence",
            contenu="thème: bleu",
            confiance="haute",
            entite="préférence",
            attribut="thème",
            portee="profile",
            citation="bleu",  # valeur isolée — interdit
            claim="assertion",
        )
    ]
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=items,
        user_message=user,
        user_message_id=uuid4(),
    )
    assert writes == []
    proposals = mem.list_proposals()
    assert proposals and proposals[0].accepted is False
    assert proposals[0].reason == "isolated_value"
    assert mem.search(actor=profile, profile_id=profile, query="bleu") == []


def test_true_assertion_same_word_accepted_with_full_utterance():
    mem = MemoryService()
    profile = uuid4()
    user = "Ma couleur préférée est le bleu foncé"
    items = [
        MemoryExtractItem(
            type="préférence",
            contenu="couleur: bleu foncé",
            confiance="haute",
            entite="préférence",
            attribut="couleur",
            citation="Ma couleur préférée est le bleu foncé",
            claim="assertion",
        )
    ]
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=items,
        user_message=user,
        user_message_id=uuid4(),
    )
    assert len(writes) == 1
    assert "bleu" in writes[0].item.content


def test_two_independent_preferences_coexist():
    mem = MemoryService()
    profile = uuid4()
    a = stable_subject_key(entity="préférence", attribute="thème", namespace="inferred")
    b = stable_subject_key(
        entity="préférence", attribute="indentation", namespace="inferred"
    )
    assert a != b
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=a,
    )
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] indentation: 2 espaces",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=b,
    )
    active = mem.list_active(actor=profile, profile_id=profile)
    assert len(active) == 2


def test_forget_blocks_alias_reintroduction():
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", scope="profile", namespace="inferred"
    )
    written = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    ).item
    op = mem.apply_op(
        op="forget",
        actor=profile,
        profile_id=profile,
        memory_id=written.id,
    )
    assert op.forgotten
    assert len(op.tombstones) >= 2

    # Alias under explicit namespace must still be blocked for inferred rewrite.
    alias = stable_subject_key(
        entity="préférence", attribute="couleur", scope="profile", namespace="explicit"
    )
    blocked = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=alias,
    )
    assert blocked.blocked is True
    assert mem.search(actor=profile, profile_id=profile, query="couleur") == []


def test_memory_policy_three_modes_two_projects():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="pol@ex.com", display_name="P")
    p1 = svc.create_project(
        owner_profile_id=profile.id, name="A", memory_policy="inherit"
    )
    p2 = svc.create_project(
        owner_profile_id=profile.id, name="B", memory_policy="project"
    )
    p_off = svc.create_project(
        owner_profile_id=profile.id, name="C", memory_policy="off"
    )

    # Profile memory
    svc.memory.write(
        actor=profile.id,
        profile_id=profile.id,
        kind=MemoryKind.SEMANTIC,
        content="ville: Lyon",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="identité", attribute="ville"),
        scope="profile",
    )
    # Project memory on p2
    svc.memory.write(
        actor=profile.id,
        profile_id=profile.id,
        project_id=p2.id,
        kind=MemoryKind.SEMANTIC,
        content="stack: rust",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(
            entity="projet", attribute="stack", scope="project", namespace="explicit"
        ),
        scope="project",
    )

    inherit = resolve_memory_policy(project=p1)
    assert inherit.mode == "inherit" and inherit.include_profile

    project_mode = resolve_memory_policy(project=p2)
    assert project_mode.mode == "project" and not project_mode.include_profile

    off = resolve_memory_policy(project=p_off)
    assert off.mode == "off" and not off.allow_read and not off.allow_write

    # inherit conversation recalls profile memory
    conv1 = svc.create_conversation(profile_id=profile.id, project_id=p1.id)
    run1, _ = svc.send_message(
        conversation_id=conv1.id,
        actor=profile.id,
        content="rappelle ma ville Lyon",
        provider="mock-alpha",
        start_executor=False,
    )
    locked1 = svc.orchestrator.working_memory(run1.id)["locked_inference"]
    assert locked1["memory_policy"]["mode"] == "inherit"
    list(svc.stream_run(run1.id))
    recalled1 = svc.orchestrator.working_memory(run1.id).get("memory_recalled") or []
    assert any("ville" in (r.get("subject_key") or "") for r in recalled1)

    # project mode excludes profile memory
    conv2 = svc.create_conversation(profile_id=profile.id, project_id=p2.id)
    run2, _ = svc.send_message(
        conversation_id=conv2.id,
        actor=profile.id,
        content="rappelle la stack rust du projet",
        provider="mock-alpha",
        start_executor=False,
    )
    locked2 = svc.orchestrator.working_memory(run2.id)["locked_inference"]
    assert locked2["memory_policy"]["mode"] == "project"
    list(svc.stream_run(run2.id))
    recalled2 = svc.orchestrator.working_memory(run2.id).get("memory_recalled") or []
    assert not any("ville" in (r.get("subject_key") or "") for r in recalled2)
    assert any("stack" in (r.get("subject_key") or "") for r in recalled2)

    # off → no recall
    conv3 = svc.create_conversation(profile_id=profile.id, project_id=p_off.id)
    run3, _ = svc.send_message(
        conversation_id=conv3.id,
        actor=profile.id,
        content="rappel mémoire",
        provider="mock-alpha",
        start_executor=False,
    )
    assert (
        svc.orchestrator.working_memory(run3.id)["locked_inference"]["memory_policy"][
            "mode"
        ]
        == "off"
    )
    list(svc.stream_run(run3.id))
    assert svc.orchestrator.working_memory(run3.id).get("memory_recalled") == []


def test_sql_filtered_search_via_fake_store():
    from tests.test_lot1_memory_context import _FakeMemoryStore

    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    project = uuid4()
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="pref: alpha",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="explicit:profile:pref:alpha",
    )
    mem.write(
        actor=profile,
        profile_id=profile,
        project_id=project,
        kind=MemoryKind.SEMANTIC,
        content="pref: beta",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="explicit:project:pref:beta",
        scope="project",
    )
    # Fresh facade — SQL path only hydrates matched ids.
    mem2 = MemoryService(store=store)
    before = mem2._sql_search_calls
    hits = mem2.search(
        actor=profile,
        profile_id=profile,
        project_id=project,
        query="beta",
        include_profile=False,
        include_project=True,
        limit=5,
    )
    assert mem2._sql_search_calls == before + 1
    assert len(hits) == 1
    assert "beta" in hits[0].content
    # Profile-only query with include_profile
    hits2 = mem2.search(
        actor=profile,
        profile_id=profile,
        query="alpha",
        include_profile=True,
        include_project=False,
    )
    assert len(hits2) == 1


def test_compaction_delta_versioned_and_invalidated_on_edit():
    store = InMemoryCompactionStore()
    svc = _svc(compaction_store=store)
    profile, _ = svc.bootstrap_profile(email="cmp@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)

    # Seed enough messages to trigger compaction.
    for i in range(6):
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=f"tour seed {i} contrainte exacte X{i}",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))

    # Align durable checkpoint on current old prefix (versioned).
    msgs = svc.workspace.list_messages(conv.id, actor=profile.id)
    old, _recent = split_history(msgs, recent_keep=2, trigger_turns=4)
    assert old
    fp = _history_fingerprint(old)
    prior = store.latest(conv.id)
    row = store.append(
        conversation_id=conv.id,
        profile_id=profile.id,
        summary="FAITS_ETABLIS : contrainte exacte X0\nENGAGEMENTS :\nQUESTIONS_OUVERTES :\nSTYLE :",
        fingerprint=fp,
        message_ids=[str(m.id) for m in old],
    )
    assert row.version == ((prior.version + 1) if prior else 1)

    run_ok, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="demande la contrainte exacte",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run_ok.id))
    working = svc.orchestrator.working_memory(run_ok.id)
    assert working.get("compaction_prefix_ok") is True
    assert int(working.get("compaction_version") or 0) >= row.version
    assert "contrainte" in (working.get("compaction_summary") or "")

    # Edit an old covered message → fingerprint mismatch → checkpoint discarded.
    victim = old[0]
    svc.workspace.update_message(
        conv.id,
        victim.id,
        actor=profile.id,
        content="tour seed 0 MODIFIE — oubli souvenir",
    )
    run_bad, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="après édition",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run_bad.id))
    working2 = svc.orchestrator.working_memory(run_bad.id)
    # Prefix no longer matches durable fingerprint.
    assert working2.get("compaction_prefix_ok") is False


def test_restart_policy_and_active_memory():
    from tests.test_lot1_memory_context import _FakeMemoryStore

    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    item = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="langue: français",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="préférence", attribute="langue"),
    ).item
    mem.forget(item.id, actor=profile)

    mem2 = MemoryService(store=store)
    # Alias reintro after restart still blocked.
    alias = next(a for a in subject_aliases(item.subject_key) if a != item.subject_key)
    blocked = mem2.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="langue: français",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=alias,
    )
    assert blocked.blocked is True
    assert mem2.search(actor=profile, profile_id=profile, query="langue") == []


def test_observation_claim_stays_proposal():
    prop = build_proposal(
        MemoryExtractItem(
            type="exemple",
            contenu="mot: bleu",
            citation="le mot bleu est un exemple",
            claim="exemple",
            entite="syntaxe",
            attribut="mot",
        ),
        user_message="Pour le projet, le mot bleu est un exemple",
        user_message_id=uuid4(),
    )
    assert prop.accepted is False
    assert "observation" in prop.reason


def test_reported_third_party_not_active():
    mem = MemoryService()
    profile = uuid4()
    user = "Paul dit que ma couleur préférée est le rouge"
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="couleur: rouge",
                citation="Paul dit que ma couleur préférée est le rouge",
                claim="rapporté",
                entite="préférence",
                attribut="couleur",
            )
        ],
        user_message=user,
        user_message_id=uuid4(),
    )
    assert writes == []
