"""Non-billable admission regressions: elastic budgets and exact history."""
from uuid import uuid4

from double_miroir.app.context.builder import ContextBuilder
from double_miroir.app.conversation import ChatInferenceConfig, ConversationService
from double_miroir.domain.entities import (
    ContextBlock, ContextBucket, MessageRole, TokenBudget,
)


def test_elastic_reuses_idle_data_budget_without_touching_reserve():
    builder = ContextBuilder()
    budget = TokenBudget(instructions=50, tools=50, evidence=100, memory=100,
                         history=100, artifacts=100, output_reserve=200)
    evidence = ContextBlock(bucket=ContextBucket.EVIDENCE,
        content="target " * 120, token_estimate=210, untrusted=True)
    history = ContextBlock(bucket=ContextBucket.HISTORY,
        content="past", token_estimate=10)
    used = {b.value: 0 for b in ContextBucket}
    selected, effective = builder._elastic_admission(
        [evidence, history], used, [], budget=budget, query="target"
    )
    assert selected == [evidence, history]
    assert effective.evidence >= 210
    assert effective.total() == budget.total()
    assert effective.output_reserve == budget.output_reserve
    assert effective.instructions == budget.instructions
    assert effective.tools == budget.tools


def test_history_not_lost_when_compaction_disabled():
    svc = ConversationService(inference=ChatInferenceConfig(
        enable_compaction=False, enable_async_memory=False,
        enable_async_postprocess=False, enable_intake_aux=False,
        recent_turns_keep=2, compaction_trigger_turns=4))
    profile, _ = svc.bootstrap_profile(email="history-gap@example.test", display_name="Test")
    conv = svc.create_conversation(profile_id=profile.id)
    witness = svc.workspace.append_message(conversation_id=conv.id,
        actor=profile.id, role=MessageRole.USER, content="WITNESS-OLD-742")
    for n in range(5):
        svc.workspace.append_message(conversation_id=conv.id,
            actor=profile.id, role=MessageRole.ASSISTANT if n % 2 == 0 else MessageRole.USER,
            content=f"Short message {n}")
    run, _ = svc.send_message(conversation_id=conv.id, actor=profile.id,
        content="Recall the witness", provider="mock-alpha", start_executor=False)
    list(svc.stream_run(run.id))
    work = svc.orchestrator.working_memory(run.id)
    assert any("WITNESS-OLD-742" in str(m.get("content")) for m in work["provider_messages"])
    assert str(witness.id) in work["compaction_uncovered_ids"]
    assert any(b.get("message_id") == str(witness.id) for b in work["context_manifest"]["blocks"])


def test_project_evidence_cannot_enter_unscoped_context():
    from double_miroir.domain.entities import Source, SourceSpan
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="scope-context@example.test", display_name="Test")
    source = Source(uri="https://example.test/secret", title="private",
                    profile_id=profile.id, project_id=uuid4())
    span = SourceSpan(source_id=source.id, start=0, end=6, text="SECRET")
    entry = svc.tools.evidence.record(source=source, span=span)
    assembly = svc.context_builder.build(profile=profile, project=None,
        evidence_entries=[entry], elastic=True)
    assert svc.context_builder.evidence is svc.tools.evidence
    assert not any("SECRET" in block.content for block in assembly.blocks)


def test_profile_memory_origin_thread_does_not_restrict_profile_scope():
    from double_miroir.domain.entities import MemoryItem, MemoryKind, MemoryScope, PreferenceOrigin
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="memory-origin@example.test", display_name="Test")
    current, other = uuid4(), uuid4()
    global_memory = MemoryItem(profile_id=profile.id, conversation_id=other,
        scope=MemoryScope.PROFILE, kind=MemoryKind.SEMANTIC,
        preference_origin=PreferenceOrigin.EXPLICIT, content="GLOBAL-WITNESS")
    thread_memory = global_memory.model_copy(update={
        "id": uuid4(), "scope": MemoryScope.THREAD, "content": "THREAD-SECRET"})
    assembly = svc.context_builder.build(profile=profile, project=None,
        conversation_id=current, memories=[global_memory, thread_memory], elastic=True)
    assert global_memory.id in {b.memory_id for b in assembly.blocks}
    assert thread_memory.id not in {b.memory_id for b in assembly.blocks}


def test_tool_evidence_is_visible_to_context_in_its_own_scope():
    from double_miroir.domain.entities import Source, SourceSpan
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="shared-evidence@example.test", display_name="Test")
    project = svc.create_project(owner_profile_id=profile.id, name="P")
    run_id = uuid4()
    source = Source(uri="https://example.test/receipt", title="Evidence",
                    profile_id=profile.id, project_id=project.id)
    span = SourceSpan(source_id=source.id, start=0, end=15, text="VISIBLE-WITNESS")
    svc.tools.evidence.record(source=source, span=span, run_id=run_id)
    assembly = svc.context_builder.build(profile=profile, project=project,
        run_id=run_id, elastic=True)
    assert any(block.span_id == span.id and "VISIBLE-WITNESS" in block.content
               for block in assembly.blocks)
    outside = svc.context_builder.build(profile=profile, project=None,
        run_id=run_id, elastic=True)
    assert not any(block.span_id == span.id for block in outside.blocks)
