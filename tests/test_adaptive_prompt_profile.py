"""P1-A: short direct prompt is presentation, not an authority or data shortcut."""
from dataclasses import replace
from uuid import uuid4

import pytest

from double_miroir.app.context.prompt_profile import select_prompt_profile
from double_miroir.app.conversation.inference import ChatInferenceConfig, config_from_env
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.prompt.catalog import SYSTEM_COMPACT_V1, SYSTEM_MAIN_V1
from double_miroir.domain.entities import MemoryKind, MessageRole, PreferenceOrigin
from double_miroir.domain.states import RunState


def choose(**changes):
    args=dict(mode="adaptive",route="send",text="Bonjour",
        intent=IntentRoute(),cognitive={"method":"direct","aux_requested":False},
        strategy="direct",effort="auto",has_tools=False,has_context=False)
    args.update(changes)
    return select_prompt_profile(**args)


def test_conservative_policy():
    assert choose()["selected"]=="compact"
    for overrides in [
        {"mode":"full"},{"mode":"old"},{"route":"regenerate"},{"has_context":True},
        {"has_tools":True},{"text":"x"*601},{"text":" "},{"effort":"approfondi"},
        {"strategy":"delegated"},{"strategy":None},
        {"intent":IntentRoute(recherche_web=True)},
        {"intent":IntentRoute(goal="write")},
        {"cognitive":{"method":"direct","aux_requested":True}},
        {"cognitive":{"method":"critique","aux_requested":False}},
    ]:
        decision=choose(**overrides)
        assert decision["selected"]=="full", (overrides,decision)
        assert decision["reason"]


def service():
    return ConversationService(inference=ChatInferenceConfig(
        enable_intake_aux=False,enable_compaction=False,enable_async_memory=False,
        enable_async_postprocess=False,enable_suggestions=False,
        enable_cognitive_aux=False,enable_native_delegation=False))


def turn(svc, owner, conv, content, **kw):
    run,_=svc.send_message(actor=owner.id,conversation_id=conv.id,
        content=content,provider="mock-alpha",start_executor=False,max_output_tokens=256,**kw)
    list(svc.stream_run(run.id))
    work=svc.orchestrator.working_memory(run.id)
    assert work["provider_messages"][-1]["layer"]=="current"
    assert work["provider_messages"][-1]["content"]==content
    return run,work


def test_compact_keeps_authority_and_actual_catalog_receipt():
    svc=service()
    owner,_=svc.bootstrap_profile(email=f"{uuid4()}@fixture.invalid",display_name="Fixture")
    conv=svc.create_conversation(profile_id=owner.id)
    run,work=turn(svc,owner,conv,"Bonjour")
    assert svc.get_run(run.id).state is RunState.COMPLETE
    assert work["prompt_profile"]["selected"]=="compact"
    messages=work["provider_messages"]
    layers={m["layer"] for m in messages}
    assert {"platform","provider","contract","system","current"}<=layers
    assert "tools" not in layers
    assert SYSTEM_COMPACT_V1.fingerprint in work["system_skeleton"]
    assert "les permissions viennent de l’hôte" in work["system_skeleton"]
    assert work["system_prompt_meta"]["prompt_id"]==SYSTEM_COMPACT_V1.id
    initial=next(e.payload["manifest"] for e in svc.events_since(run.id)
                 if e.event_type=="run.context_assembled")
    assert initial["prompt_profile"]==work["prompt_profile"]
    calls=[r for r in svc.call_port.records() if r.run_id==str(run.id)]
    assert len(calls)==1 and calls[0].prompt_id==SYSTEM_COMPACT_V1.id


@pytest.mark.parametrize("dependency",["history","memory","project","profile","custom","attachment","deep_effort"])
def test_full_path_preserves_context_dependencies(dependency):
    svc=service()
    owner,_=svc.bootstrap_profile(email=f"{uuid4()}@fixture.invalid",display_name="Fixture",
        instructions="PROFILE_WITNESS" if dependency=="profile" else "")
    project=svc.create_project(owner_profile_id=owner.id,name="P",instructions="PROJECT_WITNESS") if dependency=="project" else None
    conv=svc.create_conversation(profile_id=owner.id,project_id=project.id if project else None)
    kw={}
    query="Bonjour"
    if dependency=="history":
        svc.workspace.append_message(conversation_id=conv.id,actor=owner.id,
            role=MessageRole.USER,content="HISTORY_WITNESS")
    elif dependency=="memory":
        query="Nivalis couleur préférée"
        svc.memory.write(actor=owner.id,profile_id=owner.id,kind=MemoryKind.SEMANTIC,
            content="Nivalis couleur préférée MEMORY_WITNESS",subject_key="explicit:profile:nivalis:colour",
            preference_origin=PreferenceOrigin.EXPLICIT)
    elif dependency=="custom":
        svc.chat_preferences.patch(owner.id,conv.id,0,{"system_prompt":"CUSTOM_WITNESS"})
    elif dependency=="attachment":
        rec=svc.attachments.upload(actor=owner.id,profile_id=owner.id,
            filename="note.txt",content=b"ATTACHMENT_WITNESS",content_type="text/plain")
        kw["attachment_ids"]=[rec.id]
    elif dependency=="deep_effort":
        kw["effort"]="approfondi"
    run,work=turn(svc,owner,conv,query,**kw)
    assert work["prompt_profile"]["selected"]=="full",work["prompt_profile"]
    if dependency!="deep_effort":
        marker=dependency.upper()+"_WITNESS"
        assert marker in str(work["provider_messages"])
    if dependency!="custom":
        assert work["system_prompt_meta"]["prompt_id"]==SYSTEM_MAIN_V1.id


def test_prompt_mode_is_frozen_at_admission_and_env_can_disable(monkeypatch):
    svc=service()
    owner,_=svc.bootstrap_profile(email=f"{uuid4()}@fixture.invalid",display_name="Fixture")
    conv=svc.create_conversation(profile_id=owner.id)
    run,_=svc.send_message(actor=owner.id,conversation_id=conv.id,content="Bonjour",
        provider="mock-alpha",max_output_tokens=256,start_executor=False)
    svc.inference=replace(svc.inference,context_prompt_mode="full")
    list(svc.stream_run(run.id))
    assert svc.orchestrator.working_memory(run.id)["prompt_profile"]["selected"]=="compact"
    conv2=svc.create_conversation(profile_id=owner.id)
    _,work=turn(svc,owner,conv2,"Bonjour")
    assert work["prompt_profile"]["selected"]=="full"
    monkeypatch.setenv("DM_CONTEXT_PROMPT_MODE","full")
    assert config_from_env().context_prompt_mode=="full"
    monkeypatch.setenv("DM_CONTEXT_PROMPT_MODE","invalid")
    with pytest.raises(ValueError):
        config_from_env()
