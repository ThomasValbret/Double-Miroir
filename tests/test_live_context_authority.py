"""Lot 24: test the actual provider boundary, not a policy label or a UI mock."""
from dataclasses import replace
from uuid import uuid4

import pytest

from double_miroir.adapters.providers.base import StreamChunk
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.domain.entities import MemoryKind, PreferenceOrigin, MessageRole
from double_miroir.domain.errors import DomainError, IsolationError
from double_miroir.domain.states import RunState


def quiet(svc):
    svc.inference=replace(svc.inference,enable_intake_aux=False,
        enable_async_memory=False,enable_compaction=False,enable_cognitive_aux=False,
        enable_suggestions=False,enable_async_postprocess=False)
    return svc


def capture(monkeypatch, provider=MockAlphaProvider):
    calls=[]
    def stream(self,messages,**kwargs):
        calls.append(str(messages))
        yield StreamChunk(text="NEUTRAL",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                          usage={"input_tokens":100,"output_tokens":5})
    monkeypatch.setattr(provider,"stream",stream)
    return calls


def local():
    svc=quiet(ConversationService())
    profile,_=svc.bootstrap_profile(email=f"{uuid4()}@example.test",display_name="Fixture")
    project=svc.create_project(owner_profile_id=profile.id,name="Fixture")
    conv=svc.create_conversation(profile_id=profile.id,project_id=project.id)
    return svc,profile,project,conv


def send(svc,profile,conv,text="Sentinelle cobalt",**kw):
    return svc.send_message(actor=profile.id,conversation_id=conv.id,
        content=text,max_output_tokens=256,start_executor=False,**kw)[0]


def remember(svc,profile):
    return svc.memory.write(actor=profile.id,profile_id=profile.id,kind=MemoryKind.SEMANTIC,
        content="Sentinelle cobalt MEM_PRIVATE_24",subject_key="explicit:profile:fixture:cobalt",
        preference_origin=PreferenceOrigin.EXPLICIT).item


def assembled(svc,run):
    iterator=svc.stream_run(run.id)
    for event in iterator:
        if event.event_type=="run.context_assembled":
            return iterator,svc.orchestrator.working_memory(run.id)
    pytest.fail("No actual context assembled: "+str(svc.get_run(run.id).state))


def blocked(svc,run,calls,reason):
    assert not calls
    assert svc.get_run(run.id).state is RunState.FAILED
    events=svc.events_since(run.id,0)
    assert any(e.event_type=="run.context_authority_denied" and
               e.payload["reason"]==reason for e in events)
    assert not any(e.event_type=="run.call_record" and
                   e.payload.get("phase","").startswith("main") for e in events)


@pytest.mark.parametrize("change",["memory","biography","transcript"])
def test_private_context_revoked_after_assembly_before_provider(monkeypatch,change):
    svc,profile,project,conv=local()
    calls=capture(monkeypatch)
    if change=="memory":
        item=remember(svc,profile)
        marker="MEM_PRIVATE_24"
    elif change=="biography":
        svc.chat_preferences.patch(profile.id,None,0,{"biography":"BIO_PRIVATE_24"})
        marker="BIO_PRIVATE_24"
    else:
        msg=svc.workspace.append_message(conversation_id=conv.id,actor=profile.id,
            role=MessageRole.USER,content="HISTORY_PRIVATE_24")
        marker="HISTORY_PRIVATE_24"
    run=send(svc,profile,conv)
    iterator,working=assembled(svc,run)
    try:
        assert marker in str(working["provider_messages"])
        assert not calls
        if change=="memory":
            svc.memory.lifecycle(item.id,actor=profile.id,version=item.version,action="archive")
            reason="memory_changed_or_revoked"
        elif change=="biography":
            svc.chat_preferences.patch(profile.id,None,1,{"biography":""})
            reason="biography_changed_or_revoked"
        else:
            svc.workspace.update_message(conv.id,msg.id,actor=profile.id,hidden=True)
            reason="transcript_changed_or_hidden"
        list(iterator)
        blocked(svc,run,calls,reason)
    finally:
        iterator.close()


def test_refused_edit_and_regenerate_leave_visible_lineage_unchanged(monkeypatch):
    svc,profile,project,conv=local()
    calls=capture(monkeypatch)
    with pytest.raises(DomainError):
        svc.send_message(actor=profile.id,conversation_id=conv.id,content="bad ceiling",
                         max_output_tokens="invalid",start_executor=False)
    assert svc.list_messages(conv.id,actor=profile.id)==[]
    run,user=svc.send_message(actor=profile.id,conversation_id=conv.id,
                              content="Original",max_output_tokens=256,start_executor=False)
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE
    assistant=svc.get_run(run.id).assistant_message_id
    def snapshot():
        return [(m.id,m.hidden,m.content) for m in svc.list_messages(conv.id,actor=profile.id,include_hidden=True)]
    original=snapshot()
    for bad in [{"provider":"nonexistent"},{"max_output_tokens":"invalid"}]:
        with pytest.raises(DomainError):
            svc.edit_and_resend(actor=profile.id,conversation_id=conv.id,message_id=user.id,
                               content="Edit",start_executor=False,**bad)
        assert snapshot()==original
        with pytest.raises(DomainError):
            svc.regenerate(actor=profile.id,conversation_id=conv.id,assistant_message_id=assistant,
                           start_executor=False,**bad)
        assert snapshot()==original
    assert len(calls)==1
    # Valid regeneration still uses the real visible user anchor.
    replacement,_=svc.regenerate(actor=profile.id,conversation_id=conv.id,
                                  assistant_message_id=assistant,start_executor=False)
    list(svc.stream_run(replacement.id))
    assert svc.get_run(replacement.id).state is RunState.COMPLETE
    assert len(calls)==2


def test_project_member_cannot_admit_as_owner():
    svc,profile,project,conv=local()
    member,_=svc.bootstrap_profile(email=f"{uuid4()}@example.test",display_name="Member")
    svc.workspace.add_project_member(project.id,member.id,actor=profile.id)
    assert svc.workspace.get_conversation(conv.id,actor=member.id).id==conv.id
    with pytest.raises(IsolationError,match="owner"):
        svc.send_message(actor=member.id,conversation_id=conv.id,content="Do not act as owner",
                         start_executor=False)
    assert svc.list_messages(conv.id,actor=profile.id)==[]


def test_project_source_public_id_not_admissible_outside_project():
    svc,profile,project,conv=local()
    source=svc.project_sources.add(actor=profile.id,profile_id=profile.id,project_id=project.id,
                                   kind="attachment",ref_id=str(uuid4()),label="private")
    result=svc.project_sources.resolve_for_admission(actor=profile.id,project_id=None,source_ids=[str(source.id)])
    assert result["admitted_source_ids"]==[]
    assert result["rejected"][0]["status"]=="detached"


def test_pg_live_policy_between_two_processes_never_widens(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    quiet(app)
    calls=capture(monkeypatch)
    remember(app,owner)
    app.chat_preferences.patch(owner.id,None,0,{"biography":"BIO_PG_24"})
    app2=quiet(compose_service(database_url=require_database_url()))
    run=send(app,owner,conv)
    app2.workspace.update_project(project.id,actor=owner.id,memory_policy="off")
    assert app.workspace.get_project(project.id,actor=owner.id).memory_policy=="off"
    list(app.stream_run(run.id))
    blocked(app,run,calls,"project_memory_policy_narrowed")
    # Widening a project after admission cannot widen the pending turn.
    frozen_off=send(app,owner,conv)
    app2.workspace.update_project(project.id,actor=owner.id,memory_policy="inherit")
    list(app.stream_run(frozen_off.id))
    assert app.get_run(frozen_off.id).state is RunState.COMPLETE
    assert len(calls)==1 and "MEM_PRIVATE_24" not in calls[-1] and "BIO_PG_24" not in calls[-1]
    normal=send(app,owner,conv)
    list(app.stream_run(normal.id))
    assert app.get_run(normal.id).state is RunState.COMPLETE
    assert len(calls)==2 and "MEM_PRIVATE_24" in calls[-1] and "BIO_PG_24" in calls[-1]


def test_pg_revoked_attachment_and_connection_between_processes(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    quiet(app)
    calls=capture(monkeypatch)
    rec=app.attachments.upload(actor=owner.id,profile_id=owner.id,project_id=project.id,
        filename="private.txt",content=b"ATTACHMENT_PRIVATE_24",content_type="text/plain")
    app2=quiet(compose_service(database_url=require_database_url()))
    run=send(app,owner,conv,attachment_ids=[rec.id])
    iterator,working=assembled(app,run)
    try:
        assert "ATTACHMENT_PRIVATE_24" in str(working["provider_messages"])
        app2.attachments.revoke(rec.id,actor=owner.id)
        with pytest.raises(DomainError):
            app.attachments.get(rec.id,actor=owner.id)
        list(iterator)
        blocked(app,run,calls,"attachment_changed_or_revoked")
    finally:
        iterator.close()
    # Actual OpenAI adapter, no network: the stream is replaced with a strict
    # capture. Default endpoint is intentionally left empty in configuration.
    conn=app.connections.add(kind="openai",api_key="fixture-not-a-real-key",
                             models=["gpt-4o"],profile_id=owner.id)
    live_calls=capture(monkeypatch,OpenAICompatibleProvider)
    run=send(app,owner,conv,provider="openai",model="gpt-4o",connection_id=conn.id)
    iterator,working=assembled(app,run)
    try:
        app2.connections.disable(conn.id,actor=owner.id)
        list(iterator)
        blocked(app,run,live_calls,"connection_changed_or_disabled")
    finally:
        iterator.close()
    app2.connections.enable(conn.id,actor=owner.id)
    valid=send(app,owner,conv,provider="openai",model="gpt-4o",connection_id=conn.id)
    list(app.stream_run(valid.id))
    assert app.get_run(valid.id).state is RunState.COMPLETE
    assert len(live_calls)==1
