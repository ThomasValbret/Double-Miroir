"""Étape 4 — mémoire sourcée, pièces (tête+queue), Canvas version+diff."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.attachments import AttachmentPipeline, AttachmentService
from double_miroir.app.artifacts.manager import ArtifactManager
from double_miroir.app.context.builder import ContextBuilder
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.embeddings import EmbeddingService
from double_miroir.app.memory import MemoryService
from double_miroir.app.tools.files import FileReadTool
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import (
    ArtifactKind,
    MemoryKind,
    MemoryStatus,
    PreferenceOrigin,
    Profile,
    Project,
)


def test_preference_correct_one_active_forget_reindex():
    emb = EmbeddingService(default_provider="local")
    mem = MemoryService(embeddings=emb)
    profile = uuid4()

    first = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="couleur préférée: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:couleur",
        source_span="msg:1",
        scope="profile",
    ).item
    assert first.status == MemoryStatus.ACTIVE
    assert emb.indexed_count(tenant_id=str(profile)) == 1

    # Restart simulation: new service sharing same embeddings index is not required;
    # recall via search after "restart" of the MemoryService facade with re-seed.
    ops_before = mem._index_ops
    hits = mem.search(
        actor=profile,
        profile_id=profile,
        query="couleur",
        hybrid=True,
    )
    assert len(hits) == 1 and hits[0].content.endswith("bleu")
    # Search must NOT re-encode the corpus.
    assert mem._index_ops == ops_before

    corrected = mem.correct(
        actor=profile,
        profile_id=profile,
        subject_key="pref:couleur",
        content="couleur préférée: rouge",
        source_span="msg:2",
    )
    assert corrected.corrected is True
    assert corrected.item.status == MemoryStatus.ACTIVE
    assert corrected.item.content.endswith("rouge")
    prior = mem.get(first.id, actor=profile)
    assert prior.status == MemoryStatus.SUPERSEDED
    assert prior.content.endswith("bleu")

    active = mem.list_active(
        actor=profile, profile_id=profile, subject_key="pref:couleur"
    )
    assert len(active) == 1
    assert active[0].id == corrected.item.id

    # Forgotten → removed from index, no reappearance.
    mem.forget(corrected.item.id, actor=profile)
    assert mem.search(actor=profile, profile_id=profile, query="rouge") == []
    assert emb.indexed_count(tenant_id=str(profile)) == 0

    # Re-write after forget (réindexation).
    again = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="couleur préférée: vert",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:couleur",
    ).item
    assert again.status == MemoryStatus.ACTIVE
    assert emb.indexed_count(tenant_id=str(profile)) == 1
    hits2 = mem.search(actor=profile, profile_id=profile, query="vert", hybrid=True)
    assert len(hits2) == 1


def test_explicit_write_same_subject_auto_corrects_without_pending():
    mem = MemoryService()
    profile = uuid4()
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="couleur préférée: bleu",
        preference_origin=PreferenceOrigin.EXPLICIT,
        # subject from LHS — value-independent
    )
    result = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="couleur préférée: rouge",
        preference_origin=PreferenceOrigin.EXPLICIT,
    )
    assert result.pending_resolution is False
    assert result.corrected is True
    active = mem.list_active(actor=profile, profile_id=profile)
    assert len(active) == 1
    assert "rouge" in active[0].content


def test_long_attachment_keeps_tail_and_message_link():
    pipe = AttachmentPipeline(max_chars=200)
    svc = AttachmentService(pipeline=pipe)
    alice = uuid4()
    body = ("DEBUT-" + ("x" * 500) + "-FIN_CITABLE").encode("utf-8")
    rec = svc.upload(
        actor=alice,
        profile_id=alice,
        filename="long.txt",
        content=body,
    )
    assert rec.parse_result["truncated"] is True
    assert "FIN_CITABLE" in rec.parse_result["text"]
    assert "DEBUT-" in rec.parse_result["text"]
    segments = rec.parse_result["segments"]
    assert segments and segments[-1]["kind"] == "tail"
    assert "FIN_CITABLE" in segments[-1]["text"]

    msg_id = uuid4()
    conv_id = uuid4()
    svc.link_message(
        actor=alice,
        message_id=msg_id,
        attachment_ids=[rec.id],
        conversation_id=conv_id,
    )
    linked = svc.attachments_for_message(msg_id, actor=alice)
    assert linked[0].id == rec.id

    # Cite the end of the piece via segment API.
    seg = svc.segment(rec.id, actor=alice)
    assert "FIN_CITABLE" in seg["text"]

    refs = svc.context_references(actor=alice, attachment_ids=[rec.id], max_chars=180)
    assert "FIN_CITABLE" in refs[0]["text"]
    limits = svc.composer_limits([rec.id], actor=alice)
    assert limits["count"] == 1 and limits["files"][0]["truncated"] is True


def test_files_read_uses_attachment_pipeline_segments():
    evidence = EvidenceRegister()
    tool = FileReadTool(evidence)
    text = "AAA" + ("." * 300) + "ZZZ_END"
    tool.put_fixture("doc.txt", text.encode("utf-8"))
    out = tool.read("doc.txt", max_chars=80)
    assert out["ok"] is True
    assert out["pipeline"] == "attachment"
    assert out["segments"]
    assert out["segments"][-1]["kind"] == "tail"
    assert "ZZZ_END" in out["segments"][-1]["text"]


def test_canvas_edit_next_turn_injects_chosen_version_and_diff():
    from double_miroir.app.conversation.inference import ChatInferenceConfig

    svc = ConversationService(
        inference=ChatInferenceConfig(enable_intake_aux=False, enable_rewrite=False)
    )
    profile, _ = svc.bootstrap_profile(email="canvas4@ex.com", display_name="C4")
    conv = svc.create_conversation(profile_id=profile.id, title="canvas")
    art, v1 = svc.artifacts.create(
        profile_id=profile.id,
        title="demo.py",
        content="print('v1')\n",
        kind=ArtifactKind.CODE,
        conversation_id=conv.id,
        language="python",
    )
    v2 = svc.artifacts.add_version(
        artifact_id=art.id,
        actor=profile.id,
        content="print('v2-edited')\n",
        summary="Edited in canvas",
    )
    pin = svc.note_canvas_edit(
        artifact_id=art.id,
        actor=profile.id,
        version=v2.version,
        from_version=v1.version,
        conversation_id=conv.id,
    )
    assert pin["version"] == v2.version

    run, _user = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="relance après édition canvas",
        provider="mock-alpha",
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("canvas_pins")
    msgs = working.get("provider_messages") or []
    blob = "\n".join(str(m.get("content") or "") for m in msgs if isinstance(m, dict))
    assert "v2-edited" in blob
    assert "DIFF" in blob or "print('v1')" in blob


def test_context_builder_artifact_pin_includes_diff():
    arts = ArtifactManager()
    profile = uuid4()
    art, v1 = arts.create(
        profile_id=profile,
        title="note.md",
        content="# one\n",
        kind=ArtifactKind.DOCUMENT,
    )
    v2 = arts.add_version(
        artifact_id=art.id, actor=profile, content="# two-edited\n", summary="edit"
    )
    builder = ContextBuilder(artifacts=arts)
    assembly = builder.build(
        profile=Profile(id=profile, account_id=uuid4(), display_name="P"),
        project=Project(owner_profile_id=profile, name="p"),
        artifact_ids=[art.id],
        artifact_pins=[
            {
                "artifact_id": str(art.id),
                "version": v2.version,
                "from_version": v1.version,
                "run_id": str(uuid4()),
                "message_id": str(uuid4()),
            }
        ],
    )
    text = "\n".join(b.content for b in assembly.blocks)
    assert "two-edited" in text
    assert "pinned=true" in text
    assert f"v{v1.version}" in text
