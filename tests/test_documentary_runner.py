from uuid import uuid4

from double_miroir.app.corpus.documentary import DocumentaryRunner, segment_ranges, validate_batch
from double_miroir.app.corpus.service import CorpusService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.workers.base import DurableWorkerStore


def corpus_entries(n=4):
    corpus=CorpusService()
    owner,project=uuid4(),uuid4()
    ids=[f"doc-{i}" for i in range(n)]
    corpus.ingest_texts(actor=owner,profile_id=owner,project_id=project,
        items=[{"source_id":sid,"path":sid,"text":f"Record {i}: result {i+1}."}
               for i,sid in enumerate(ids)])
    entries,missing=corpus.documentary_entries(actor=owner,profile_id=owner,
        project_id=project,selected_source_ids=ids)
    assert not missing
    return owner,project,entries


def valid(q,batch):
    return {"segments":[{"segment_id":s["segment_id"],"revision":s["revision"],
        "status":"observations","observations":[{"claim":s["text"],"quote":s["text"]}]}
        for s in batch]}


def test_segment_ranges_no_holes():
    text="A sentence. "*3000
    ranges=list(segment_ranges(text))
    assert "".join(text[a:b] for a,b in ranges)==text
    assert max(b-a for a,b in ranges)<=1800


def test_forged_and_omitted_segments_not_counted():
    batch=[{"segment_id":"a","revision":"rev-a","start":0,"text":"exact proof"},
           {"segment_id":"b","revision":"rev-b","start":0,"text":"another proof"}]
    assert validate_batch({"segments":[{"segment_id":"a","revision":"rev-b","status":"none",
           "reason":"none","observations":[]}]},batch)=={}
    assert validate_batch({"segments":[{"segment_id":"a","revision":"rev-a","status":"observations",
           "observations":[{"claim":"fake","quote":"fabricated"}]}]},batch)=={}


def test_all_documents_not_only_lexical_hits():
    owner,project,entries=corpus_entries(8)
    workers=DurableWorkerStore()
    runner=DocumentaryRunner(workers,EvidenceRegister())
    run=uuid4()
    args=dict(run_id=run,profile_id=owner,project_id=project,question="unrelated term",
              entries=entries,missing=[],refresh=lambda:(entries,[]),call=valid,cancelled=lambda:False)
    first,obs=runner.run(**args,max_batches=1)
    assert first["documents_analyzed"]==3 and first["partial"]
    assert len(obs)==3
    # Fresh runner; persisted state, no replay of completed segments.
    next_runner=DocumentaryRunner(workers,runner.evidence)
    final,obs=next_runner.run(**args,max_batches=4)
    assert final["job_id"]==first["job_id"]
    assert final["documents_analyzed"]==8 and not final["partial"]
    assert len(obs)==8
    assert any("Record 7" in o["quote"] for o in obs)
    ledger=next_runner.admit(final,obs,run_id=run,profile_id=owner,project_id=project,max_chars=700)
    assert 0<len(ledger)<8 and final["observations_omitted"]>0
    assert all(o["marker"].startswith("[cite:") for o in ledger)


def test_snapshot_changed_fails_closed():
    owner,project,entries=corpus_entries()
    runner=DocumentaryRunner(DurableWorkerStore(),EvidenceRegister())
    report,obs=runner.run(run_id=uuid4(),profile_id=owner,project_id=project,
        question="all",entries=entries,missing=[],refresh=lambda:(entries[:-1],[]),
        call=valid,cancelled=lambda:False)
    assert report["stop_reason"]=="snapshot_changed" and not obs


def test_missing_segments_remain_pending():
    owner,project,entries=corpus_entries()
    runner=DocumentaryRunner(DurableWorkerStore(),EvidenceRegister())
    report,obs=runner.run(run_id=uuid4(),profile_id=owner,project_id=project,question="all",
        entries=entries,missing=[],refresh=lambda:(entries,[]),call=lambda q,b: {},
        cancelled=lambda:False)
    assert report["documents_analyzed"]==0 and report["partial"] and not obs


def test_resume_on_new_run_preserves_completed_segments():
    owner,project,entries=corpus_entries(8)
    runner=DocumentaryRunner(DurableWorkerStore(),EvidenceRegister())
    args=dict(profile_id=owner,project_id=project,question="all",entries=entries,missing=[],
        refresh=lambda:(entries,[]),call=valid,cancelled=lambda:False)
    first,_=runner.run(**args,run_id=uuid4(),max_batches=1)
    final,obs=runner.run(**args,run_id=uuid4(),resume_job_id=first["job_id"],max_batches=2)
    assert final["job_id"]!=first["job_id"] and final["documents_analyzed"]==8
    assert len(obs)==8 and final["batches_attempted"]==2


def test_review_only_accepts_matching_ids_and_revision():
    from double_miroir.app.corpus.documentary import validate_review
    candidates=[{"id":"0","revision":"rev0","claim":"x","quote":"y"}]
    assert validate_review({"verdicts":[{"id":"0","revision":"wrong","verdict":"supported"}]},candidates)=={}
    assert validate_review({"verdicts":[{"id":"0","revision":"rev0","verdict":"supported"}]},candidates)=={"0":"supported"}


def test_documentary_citations_do_not_trigger_public_search():
    from double_miroir.app.conversation.intake import run_intake
    from double_miroir.app.conversation.inference import ChatInferenceConfig
    intent,_=run_intake(None,message="Analyse tous les documents avec sources et citations",
                       history=[],config=ChatInferenceConfig())
    assert intent.corpus_mode=="exhaustive" and not intent.recherche_web


def test_chat_exhaustive_batch_and_final_context(monkeypatch,tmp_path):
    import json
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.adapters.providers.base import CompletionResult
    from double_miroir.app.conversation.service import ConversationService
    from double_miroir.app.conversation.inference import ChatInferenceConfig
    from double_miroir.app.attachments import AttachmentService
    from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
    original=MockAlphaProvider.complete
    def complete(self,req):
        prompt=req.messages[-1]["content"]
        if "ENTREE_JSON:" in prompt and '"segments"' in prompt:
            obj=json.loads(prompt.split("ENTREE_JSON:\n",1)[1])
            return CompletionResult(text=json.dumps(valid(obj["question"],obj["segments"])),
                usage={"input_tokens":100,"output_tokens":80})
        if "ENTREE_JSON:" in prompt and '"verdicts"' in prompt:
            candidates=json.loads(prompt.split("ENTREE_JSON:\n",1)[1])
            return CompletionResult(text=json.dumps({"verdicts":[{"id":row["id"],
                "revision":row["revision"],"verdict":"supported"} for row in candidates]}),
                usage={"input_tokens":100,"output_tokens":80})
        return original(self,req)
    monkeypatch.setattr(MockAlphaProvider,"complete",complete)
    att=AttachmentService(store=InMemoryAttachmentStore(),root=tmp_path)
    svc=ConversationService(attachments=att,inference=ChatInferenceConfig(
        enable_async_memory=False,enable_compaction=False,enable_cognitive_aux=False))
    owner,_=svc.bootstrap_profile(email=f"doc-{uuid4()}@test.local",display_name="Doc")
    conv=svc.create_conversation(profile_id=owner.id)
    doc=att.upload(actor=owner.id,profile_id=owner.id,filename="witness.txt",
                   content=b"SECRET_LAST=9173")
    run,_=svc.send_message(conversation_id=conv.id,actor=owner.id,
        content="Analyse tous les documents",provider="mock-alpha",
        attachment_ids=[doc.id],start_executor=False)
    list(svc.stream_run(run.id))
    work=svc.orchestrator.working_memory(run.id)
    report=work["documentary_report"]
    assert report["documents_analyzed"]==1 and report["observations_admitted"]==1
    assert any("SECRET_LAST=9173" in str(m.get("content")) for m in work["provider_messages"])
    assert any(r.phase=="corpus.batch" and r.run_id==str(run.id) for r in svc.call_port.records())
