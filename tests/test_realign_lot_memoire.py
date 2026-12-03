"""Réalignement Partie I étape 4 — sens, offsets, FTS termes, oubli/alias."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.conversation.memory_async import (
    MemoryExtractItem,
    build_proposal,
    commit_extracted,
)
from double_miroir.app.memory.policy import resolve_memory_policy
from double_miroir.app.memory.service import (
    MemoryService,
    stable_subject_key,
    subject_aliases,
    useful_search_terms,
)
from double_miroir.app.prompt.catalog import MEMORY_EXTRACT_V1
from double_miroir.domain.entities import MemoryKind, PreferenceOrigin, Project


def test_bleu_isole_rejete():
    prop = build_proposal(
        MemoryExtractItem(
            type="préférence",
            contenu="thème: bleu",
            citation="bleu",
            entite="préférence",
            attribut="thème",
            confiance="haute",
        ),
        user_message="Pour le projet, le mot bleu est un exemple",
        user_message_id=uuid4(),
    )
    assert prop.accepted is False
    assert prop.reason == "isolated_value"


def test_phrase_avec_exemple_rejetee():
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
    assert "exemple" in prop.reason or prop.reason.startswith("observation")


def test_repas_servi_ne_enregistre_pas_theme_jaune():
    """Témoin : citation exacte hors-sujet → hors mémoire active."""
    mem = MemoryService()
    profile = uuid4()
    user = "Le repas est servi demain"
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
                citation=user,
                claim="assertion",
            )
        ],
        user_message=user,
        user_message_id=uuid4(),
    )
    assert writes == []
    prop = mem.list_proposals()[0]
    assert prop.accepted is False
    assert prop.reason in {"unsupported_value", "semantic_mismatch"}
    assert mem.search(actor=profile, profile_id=profile, query="thème jaune") == []


def test_proposition_legitime_acceptee():
    mem = MemoryService()
    profile = uuid4()
    user = "Je préfère le thème sombre pour l'éditeur"
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="thème: sombre",
                confiance="moyenne",
                entite="préférence",
                attribut="thème",
                citation=user,
                claim="assertion",
            )
        ],
        user_message=user,
        user_message_id=uuid4(),
    )
    assert len(writes) == 1
    assert "sombre" in writes[0].item.content


def test_mauvais_offsets_rejetes_meme_si_citation_presente():
    user = "Ma couleur préférée est le bleu"
    prop = build_proposal(
        MemoryExtractItem(
            type="préférence",
            contenu="couleur: bleu",
            citation="Ma couleur préférée est le bleu",
            start=0,
            end=5,  # « Ma co » — faux
            entite="préférence",
            attribut="couleur",
            confiance="haute",
        ),
        user_message=user,
        user_message_id=uuid4(),
    )
    assert prop.accepted is False
    assert prop.reason == "offset_mismatch"


def test_citation_tiers_hors_actif():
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
                citation=user,
                claim="assertion",
                entite="préférence",
                attribut="couleur",
                confiance="haute",
            )
        ],
        user_message=user,
        user_message_id=uuid4(),
    )
    assert writes == []


def test_negation_et_correction_versionnent():
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="thème", namespace="inferred"
    )
    first = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    ).item
    user = "Finalement je ne veux plus le thème sombre, passe au clair"
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="thème: clair",
                citation=user,
                claim="correction",
                entite="préférence",
                attribut="thème",
                confiance="haute",
            )
        ],
        user_message=user,
        user_message_id=uuid4(),
    )
    assert len(writes) == 1
    active = mem.list_active(actor=profile, profile_id=profile, subject_key=subject)
    assert active and "clair" in active[0].content
    assert active[0].version >= first.version


def test_alias_oubli_bloque_reintroduction():
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="couleur", namespace="inferred"
    )
    item = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    ).item
    mem.apply_op(op="forget", actor=profile, profile_id=profile, memory_id=item.id)
    alias = next(a for a in subject_aliases(subject) if a != subject)
    blocked = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] couleur: bleu",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=alias,
    )
    assert blocked.blocked is True


def test_job_extract_apres_oubli_reste_bloque():
    """Job d'extraction lancé avant oubli : écriture différée voit la tombstone."""
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="langue", namespace="inferred"
    )
    item = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] langue: français",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    ).item
    pending = [
        MemoryExtractItem(
            type="préférence",
            contenu="langue: français",
            citation="Ma langue préférée est le français",
            entite="préférence",
            attribut="langue",
            claim="assertion",
        )
    ]
    mem.forget(item.id, actor=profile)
    writes = commit_extracted(
        mem,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=pending,
        user_message="Ma langue préférée est le français",
        user_message_id=uuid4(),
    )
    assert writes == []
    assert mem.search(actor=profile, profile_id=profile, query="langue") == []


def test_fts_termes_utiles_pas_phrase_entiere():
    phrase = (
        "peux-tu me rappeler s'il te plaît ma préférence de thème sombre "
        "pour l'éditeur quand je travaille le soir"
    )
    terms = useful_search_terms(phrase, max_terms=8)
    assert terms
    assert "peux" not in terms
    assert "rappeler" not in terms or "thème" in terms or "sombre" in terms or "préférence" in terms
    assert " ".join(terms) != phrase.lower()
    assert len(terms) <= 8

    from test_lot1_memory_context import _FakeMemoryStore

    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="préférence", attribute="thème"),
        passage="Je préfère le thème sombre",
    )
    mem2 = MemoryService(store=store)
    hits = mem2.search(
        actor=profile,
        profile_id=profile,
        query=phrase,
        hybrid=False,
        limit=5,
    )
    assert len(hits) == 1
    assert "sombre" in hits[0].content


def test_portee_project_preserve_temoin():
    project = Project(
        owner_profile_id=uuid4(),
        name="Seul",
        memory_policy="project",
    )
    pol = resolve_memory_policy(project=project)
    assert pol.mode == "project"
    assert pol.include_profile is False
    assert pol.force_project_writes is True
    assert pol.allow_read and pol.allow_write

    off = resolve_memory_policy(memory_policy="off")
    assert not off.allow_read and not off.allow_write

    temp = resolve_memory_policy(memory_policy="inherit", temporary=True)
    assert temp.durable_persist is False
    assert temp.include_profile is True


def test_prompt_extract_catalogue_versionne():
    assert MEMORY_EXTRACT_V1.id == "memory.extract"
    assert MEMORY_EXTRACT_V1.version.startswith("9.4")
    assert "phrase sans rapport" in MEMORY_EXTRACT_V1.content
    assert MEMORY_EXTRACT_V1.fingerprint
    assert "{exchange}" in MEMORY_EXTRACT_V1.content
