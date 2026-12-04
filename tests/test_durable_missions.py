from uuid import uuid4

import pytest

from double_miroir.app.run.orchestrator import RunOrchestrator
from double_miroir.app.tools.receipts import ReceiptLedger, PostgresReceiptLedger
from double_miroir.domain.receipts import EffectClass
from double_miroir.domain.errors import DomainError, IdempotencyConflictError
from double_miroir.domain.states import RunState


class Store:
    def __init__(self):
        self.runs={}
        self.checkpoints={}
    def upsert_run(self,run):
        self.runs[run.id]=run.model_copy(deep=True)
    def get_run(self,rid):
        return self.runs[rid].model_copy(deep=True)
    def save_run_checkpoint(self,cp):
        self.checkpoints[cp.id]=cp.model_copy(deep=True)
    def get_run_checkpoint(self,cid):
        return self.checkpoints.get(cid)


def test_durable_checkpoint_and_no_rewind():
    store=Store()
    a=RunOrchestrator(chat_store=store)
    run=a.create_run(conversation_id=uuid4(),profile_id=uuid4(),goal="mission")
    work=a.working_memory(run.id)
    work["nested"]={"rows":[1]}
    cp=a.save_checkpoint(run.id)
    work["nested"]["rows"].append(2)
    assert a.get_checkpoint(cp.id).working_memory["nested"]["rows"]==[1]
    a.advance(run.id,RunState.CONTEXTUALIZE)
    a.record_cost(run.id,0.1)
    b=RunOrchestrator(chat_store=store)
    assert b.get(run.id).state==RunState.CONTEXTUALIZE
    assert b.working_memory(run.id)["nested"]["rows"]==[1,2]
    with pytest.raises(DomainError):
        b.resume(run.id,cp.id)
    assert b.resume(run.id).budget.cost_usd_used==0.1


def test_pending_receipt_is_not_success_or_reexecution():
    from double_miroir.app.tools.builtin import build_read_tool_stack
    stack=build_read_tool_stack()
    payload={"query":"Atlas"}
    definition=stack.registry.get("search.cited")
    stack.ledger.begin(idempotency_key="pending",tool_name=definition.name,
        tool_version=definition.version,effect_class=definition.effect_class,payload=payload)
    result=stack.invoker.invoke("search.cited",payload,idempotency_key="pending")
    assert result.output["ok"] is False
    assert result.output["reconciliation_required"] is True


def test_receipt_identity_includes_operation():
    ledger=ReceiptLedger()
    ledger.begin(idempotency_key="key",tool_name="one",effect_class=EffectClass.READ,payload={})
    with pytest.raises(IdempotencyConflictError):
        ledger.begin(idempotency_key="key",tool_name="two",effect_class=EffectClass.READ,payload={})


def test_postgres_restart_admitted_run_and_receipt():
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn=require_database_url()
    a=compose_service(database_url=dsn)
    owner,_=a.bootstrap_profile(email=f"durable-{uuid4()}@localhost",display_name="Durable")
    conv=a.create_conversation(profile_id=owner.id)
    run,_=a.send_message(conversation_id=conv.id,actor=owner.id,content="Bonjour",
                         provider="mock-alpha",start_executor=False)
    b=compose_service(database_url=dsn)
    assert b.orchestrator.working_memory(run.id)["raw_user_message"]=="Bonjour"
    assert a.chat_store.try_acquire_lease(run.id,"first")
    assert not b.chat_store.try_acquire_lease(run.id,"second",ttl_seconds=0)
    a.chat_store.release_lease(run.id,"first")
    list(b.stream_run(run.id))
    assert b.get_run(run.id).state==RunState.COMPLETE
    assert b.get_run(run.id).assistant_message_id
    key=f"{run.id}:witness"
    payload={"value":"one"}
    a.tools.ledger.begin(idempotency_key=key,tool_name="witness",effect_class=EffectClass.WRITE_EXTERNAL,payload=payload)
    prior=b.tools.ledger.begin(idempotency_key=key,tool_name="witness",effect_class=EffectClass.WRITE_EXTERNAL,payload=payload)
    assert prior.status=="duplicate" and b.tools.ledger.get(key).status=="pending"
    assert b.tools.ledger.get(key).payload=={}


def test_recovery_never_promotes_partial_stream_to_complete():
    from double_miroir.app.conversation.service import ConversationService
    from double_miroir.app.conversation.inference import ChatInferenceConfig
    svc=ConversationService(inference=ChatInferenceConfig(enable_intake_aux=False,
        enable_async_memory=False,enable_async_postprocess=False))
    owner,_=svc.bootstrap_profile(email=f"interrupt-{uuid4()}@localhost",display_name="Interrupted")
    conv=svc.create_conversation(profile_id=owner.id)
    run,_=svc.send_message(conversation_id=conv.id,actor=owner.id,content="Bonjour",
        provider="mock-alpha",start_executor=False)
    for state in (RunState.CONTEXTUALIZE,RunState.PLAN,RunState.SYNTHESIZE):
        svc.orchestrator.advance(run.id,state)
    work=svc.orchestrator.working_memory(run.id)
    work["recovery_boundary"]="provider_inflight"
    svc.orchestrator.save_checkpoint(run.id)
    svc.orchestrator.journal.append(run.id,"message.token",state=RunState.SYNTHESIZE,
                                   payload={"text":"partial witness"})
    svc.orchestrator.journal.append(run.id,"message.token_done",state=RunState.SYNTHESIZE,
                                   payload={"finish_reason":"tool_calls"})
    svc.orchestrator._recovered.add(run.id)
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state==RunState.FAILED
    messages=svc.list_messages(conv.id,actor=owner.id)
    assert any("partial witness" in m.content for m in messages if m.role.value=="assistant")
    assert not svc.call_port.records()


def test_terminal_checkpoint_is_not_reopenable():
    orch=RunOrchestrator()
    run=orch.create_run(conversation_id=uuid4(),profile_id=uuid4(),goal="mission")
    orch.advance(run.id,RunState.CANCELLED)
    with pytest.raises(DomainError):
        orch.resume(run.id)


def test_postgres_cancel_does_not_overwrite_newer_progress():
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn=require_database_url()
    a=compose_service(database_url=dsn)
    owner,_=a.bootstrap_profile(email=f"cancel-{uuid4()}@localhost",display_name="Cancel")
    conv=a.create_conversation(profile_id=owner.id)
    run,_=a.send_message(conversation_id=conv.id,actor=owner.id,content="Bonjour",
                        provider="mock-alpha",start_executor=False)
    b=compose_service(database_url=dsn)
    b.orchestrator.get(run.id)
    a.orchestrator.advance(run.id,RunState.CONTEXTUALIZE)
    b.orchestrator.request_cancel(run.id)
    actual=a.chat_store.get_run(run.id)
    assert actual.state==RunState.CONTEXTUALIZE and actual.cancel_requested
    list(a.stream_run(run.id))
    assert a.get_run(run.id).state==RunState.CANCELLED


def test_guard_is_on_final_execution_invoker():
    from double_miroir.app.conversation.service import ConversationService
    svc=ConversationService()
    assert svc.tools.invoker.execution_guard==svc._effect_guard
    assert svc._execution_stack.invoker is svc.tools.invoker


def test_postgres_concurrent_command_admission():
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    from concurrent.futures import ThreadPoolExecutor
    dsn=require_database_url()
    a=compose_service(database_url=dsn)
    owner,_=a.bootstrap_profile(email=f"idem-{uuid4()}@localhost",display_name="Idem")
    conv=a.create_conversation(profile_id=owner.id)
    b=compose_service(database_url=dsn)
    args=dict(conversation_id=conv.id,actor=owner.id,content="Bonjour",
              provider="mock-alpha",start_executor=False,idempotency_key=str(uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda svc:svc.send_message(**args),[a,b]))
    assert results[0][0].id==results[1][0].id
    assert len(a.list_messages(conv.id,actor=owner.id))==1
