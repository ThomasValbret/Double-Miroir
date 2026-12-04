"""Deterministic qualification for the memory retrieval and scope contracts."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from double_miroir.app.memory.service import MemoryService
from double_miroir.app.embeddings.service import EmbeddingService, EmbeddingResult, cosine
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.memory.policy import resolve_memory_policy
from double_miroir.domain.entities import MemoryKind, MemoryScope, MessageRole, PreferenceOrigin


def write(mem, owner, text, **kwargs):
    return mem.write(actor=owner, profile_id=owner, kind=MemoryKind.SEMANTIC,
                     content=text, **kwargs).item


def test_local_concept_recall_and_offtopic():
    mem, owner = MemoryService(), uuid4()
    item = write(mem, owner, "couleur : bleu", subject_key="pref:couleur")
    assert mem.search(actor=owner, profile_id=owner, query="teinte", hybrid=False) == []
    assert [x.id for x in mem.search(actor=owner, profile_id=owner, query="teinte")] == [item.id]
    assert mem.search(actor=owner, profile_id=owner, query="recette de quiche") == []


def test_scope_and_expiry_on_empty_query():
    mem, owner, project, thread = MemoryService(), uuid4(), uuid4(), uuid4()
    glob = write(mem, owner, "global", subject_key="global")
    local = write(mem, owner, "project", project_id=project, subject_key="project")
    own = write(mem, owner, "thread", scope=MemoryScope.THREAD,
                conversation_id=thread, subject_key="thread")
    temp = write(mem, owner, "temp", scope=MemoryScope.TEMP, conversation_id=thread,
                 subject_key="temp")
    write(mem, owner, "expired", expires_at=datetime.now(timezone.utc)-timedelta(days=1),
          subject_key="expired")
    assert {x.id for x in mem.search(actor=owner, profile_id=owner)} == {glob.id}
    assert {x.id for x in mem.search(actor=owner, profile_id=owner, project_id=project,
                                   conversation_id=thread)} == {glob.id,local.id,own.id,temp.id}


def test_thread_subjects_do_not_overwrite_each_other():
    mem, owner, a, b = MemoryService(), uuid4(), uuid4(), uuid4()
    first = write(mem, owner, "mode bleu", subject_key="mode", scope="thread",
                  conversation_id=a, preference_origin=PreferenceOrigin.EXPLICIT)
    second = write(mem, owner, "mode rouge", subject_key="mode", scope="thread",
                   conversation_id=b, preference_origin=PreferenceOrigin.EXPLICIT)
    assert first.id != second.id
    assert {x.id for x in mem.search(actor=owner, profile_id=owner, conversation_id=a)} == {first.id}
    assert {x.id for x in mem.search(actor=owner, profile_id=owner, conversation_id=b)} == {second.id}


def test_out_of_order_extraction_does_not_restore_old_value():
    mem, owner = MemoryService(), uuid4()
    later = write(mem, owner, "couleur rouge", subject_key="pref:color",
                  preference_origin=PreferenceOrigin.INFERRED,
                  provenance={"source_message_created_at": "2026-12-04T11:00:00+00:00"})
    old = write(mem, owner, "couleur bleue", subject_key="pref:color",
                preference_origin=PreferenceOrigin.INFERRED,
                provenance={"source_message_created_at": "2026-12-04T10:00:00+00:00"})
    assert old.id == later.id


def fake_encoder(text):
    # Deterministic test double only: lexical-disjoint semantic pair.
    vec = [1.0, 0.0] if ("automobile" in text or "véhicule" in text) else [0.0, 1.0]
    return EmbeddingResult(id=str(uuid4()), provider="local-semantic",
                           model="test-v1", embedding=vec, dims=2)


def test_neural_candidates_without_lexical_overlap(monkeypatch):
    from double_miroir.app.embeddings import service as module
    monkeypatch.setenv("DM_MEMORY_MODEL_PATH", "/fixture-only")
    monkeypatch.setattr(module, "_local_semantic", fake_encoder)
    emb = EmbeddingService(default_provider="local")
    mem, owner, other = MemoryService(embeddings=emb), uuid4(), uuid4()
    target = write(mem, owner, "automobile électrique", subject_key="transport")
    write(mem, owner, "pizza", subject_key="food")
    write(mem, other, "automobile rouge", subject_key="other")
    assert mem.search(actor=owner, profile_id=owner, query="véhicule")[0].id == target.id
    mem.forget(target.id, actor=owner)
    assert mem.search(actor=owner, profile_id=owner, query="véhicule") == []
    assert cosine([1.0,0.0], [1.0]) == 0.0


def test_archive_recall_scoped_and_exclusion_barrier():
    svc = ConversationService(inference=ChatInferenceConfig(
        enable_async_memory=False, enable_compaction=False))
    owner, _ = svc.bootstrap_profile(email=f"archive-{uuid4()}@test.local", display_name="Test")
    old = svc.create_conversation(profile_id=owner.id)
    temp = svc.create_conversation(profile_id=owner.id, temporary=True)
    for conv, text in [(old, "Le serveur Atlas contient un témoin 742"),
                       (temp, "Atlas SECRET TEMP")]:
        svc.workspace.append_message(conversation_id=conv.id, actor=owner.id,
                                     role=MessageRole.USER, content=text)
    active = svc.create_conversation(profile_id=owner.id)
    run, _ = svc.send_message(conversation_id=active.id, actor=owner.id,
        content="Retrouve notre discussion sur Atlas", provider="mock-alpha", start_executor=False)
    hits = svc._recall_history(run, resolve_memory_policy(), "Atlas")
    assert len(hits) == 1 and hits[0]["conversation_id"] == str(old.id)
    assert hits[0]["untrusted"] and "742" in hits[0]["text"]
    item = write(svc.memory, owner.id, "Atlas", subject_key="atlas")
    svc.memory.forget(item.id, actor=owner.id)
    assert not svc.memory.historical_recall_allowed(owner.id)


def test_corpus_window_finds_tail_not_head():
    from double_miroir.app.corpus.service import CorpusService
    corpus = CorpusService()
    owner = uuid4()
    corpus.ingest_texts(actor=owner, profile_id=owner, project_id=None,
        items=[{"source_id":"doc", "title":"long", "text":"filler "*3000+" ZEBRA742 conclusion"}])
    hits = corpus.retrieve(actor=owner, profile_id=owner, project_id=None,
        query="ZEBRA742", budget_chars=1000)
    assert hits and "ZEBRA742" in hits[0].text and hits[0].char_start > 0



def test_chat_admits_semantic_concept_into_context_without_network():
    svc = ConversationService(inference=ChatInferenceConfig(
        enable_async_memory=False, enable_compaction=False, enable_intake_aux=False))
    owner, _ = svc.bootstrap_profile(email=f"hybrid-{uuid4()}@test.local", display_name="Test")
    item = write(svc.memory, owner.id, "couleur : bleu", subject_key="pref:couleur")
    conv = svc.create_conversation(profile_id=owner.id)
    run, _ = svc.send_message(conversation_id=conv.id, actor=owner.id,
        content="Quelle teinte dois-je choisir ?", provider="mock-alpha", start_executor=False)
    list(svc.stream_run(run.id))
    work = svc.orchestrator.working_memory(run.id)
    assert any(r["id"] == str(item.id) for r in work["memory_recalled"])
    assert work["memory_retrieval"]["backend"] == "local_concept"
    assert any(str(item.id) == str(b.get("memory_id")) for b in work["context_manifest"]["blocks"])


def test_temporary_policy_does_not_commit_extracted_memory():
    from double_miroir.app.conversation.memory_async import MemoryExtractItem, commit_extracted
    owner = uuid4()
    mem = MemoryService()
    text = "Je préfère le bleu."
    writes = commit_extracted(mem, actor=owner, profile_id=owner, project_id=None,
        conversation_id=uuid4(), items=[MemoryExtractItem(type="preference", contenu="bleu",
        citation=text, attribut="couleur", entite="profil")], user_message=text,
        user_message_id=uuid4(), policy=resolve_memory_policy(temporary=True))
    assert writes == [] and mem.search(actor=owner, profile_id=owner) == []
