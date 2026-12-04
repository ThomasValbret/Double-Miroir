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
