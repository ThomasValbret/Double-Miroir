"""Host-owned multi-chat memory policy. Never derive authority from model text.

Memory reads use the existing retrieval service, then verify source receipts
before ranking. Provider-scoped writes use a distinct subject namespace.
"""
from __future__ import annotations

from dataclasses import replace
from uuid import UUID
from math import isfinite
from datetime import datetime, timezone

from double_miroir.app.conversation.multi_chat import provider_family
from double_miroir.app.conversation.memory_async import (
    commit_extracted, extract_memories, has_durable_memory_signal, MEMORY_EXTRACT_V1)
from double_miroir.app.memory.policy import resolve_memory_policy, filter_memories_for_policy
from double_miroir.app.memory.retrieval import historical_excerpt
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.domain.errors import DomainError
from double_miroir.domain.entities import MemoryScope, MemoryStatus


class MultiMemory:
    def __init__(self,svc):
        self.svc=svc
        self.pg=getattr(svc.chat_store,"pg",None)

    @staticmethod
    def mode(turn):
        # Lot 21 checkpoint with no explicit memory consent remains fresh.
        mode=turn.get("memory_mode","fresh")
        if mode not in {"shared","provider","biography","fresh"}:
            raise DomainError("Unknown multi-chat memory mode")
        if mode!="fresh" and turn.get("memory_consent") is not True:
            raise DomainError("Missing multi-chat memory consent")
        return mode

    @staticmethod
    def policy(base,mode):
        if mode in {"shared","provider"}:
            return base
        return replace(base,mode="off",allow_read=False,allow_write=False,
                       include_profile=False,include_project=False,force_project_writes=False,
                       durable_persist=False)

    def admission(self,actor,turn,base,preferences):
        mode=self.mode(turn)
        if mode in {"shared","biography"} and base.include_profile:
            preferences["biography"]=self.svc.chat_preferences.get(actor)["biography"]
        else:
            preferences["biography"]=""
        preferences["multi_memory_mode"]=mode
        preferences["multi_memory_base"]=base.as_dict()
        return self.policy(base,mode)

    def live_base(self,run):
        conv=self.svc.lifecycle.thread(run.profile_id,run.conversation_id)
        if conv.archived or conv.temporary or conv.project_id!=run.project_id:
            raise DomainError("Multi-chat scope revoked")
        project=self.svc.workspace.get_project(run.project_id,actor=run.profile_id) if run.project_id else None
        return resolve_memory_policy(project=project,project_id=run.project_id)

    def live_policy(self,run,working):
        turn=working["multi_turn"]
        mode=self.mode(turn)
        base=self.live_base(run)
        frozen=(working.get("chat_preferences") or {}).get("multi_memory_base")
        # Never widen after admission; a changed scope requires a new run.
        if frozen is not None and frozen!=base.as_dict():
            raise DomainError("Project memory policy changed after admission")
        if frozen is None and mode!="fresh":
            raise DomainError("Missing frozen memory scope")
        return self.policy(base,mode)

    def _source(self,run,policy,rid,message_id,family=None):
        """Actual successful main participation + exact user/assistant source.

        Comparing UUIDs as text avoids parsing untrusted legacy provenance.
        Private project provenance cannot be laundered into a global row.
        """
        if not rid or not message_id or not self.pg:
            return None
        rows=self.pg.fetchall("""SELECT r.id,c.id,c.project_id,m.content,m.role,
            EXISTS(SELECT 1 FROM multi_chat_cycles mc WHERE mc.conversation_id=c.id),
            (SELECT e.payload->>'memory_mode' FROM run_events e
              WHERE e.run_id=r.id AND e.event_type='multi.speaker_admitted' ORDER BY e.seq LIMIT 1)
            FROM runs r JOIN conversations c ON c.id=r.conversation_id AND c.profile_id=r.profile_id
            JOIN messages m ON m.conversation_id=c.id AND m.profile_id=r.profile_id
            WHERE r.id::text=%s AND m.id::text=%s AND r.profile_id=%s AND r.state='COMPLETE'
            AND c.archived=false AND c.temporary=false AND m.hidden=false
            AND ((m.role='user' AND m.id=r.user_message_id) OR
                 (m.role='assistant' AND m.id=r.assistant_message_id AND m.run_id=r.id))
            AND NOT (m.role='assistant' AND EXISTS(SELECT 1 FROM run_events e WHERE e.run_id=r.id
                AND e.event_type='multi.speaker_admitted' AND COALESCE(e.payload->>'source_count','0')<>'0'))
            AND EXISTS(SELECT 1 FROM conversation_provider_participation p
                WHERE p.run_id=r.id AND p.conversation_id=c.id AND p.profile_id=r.profile_id
                AND (%s::text IS NULL OR p.provider_family=%s))
            """,(str(rid),str(message_id),str(run.profile_id),family,family))
        if not rows:
            return None
        source_run,thread,pid,content,role,is_multi,mode=rows[0]
        if is_multi and mode not in {"shared","provider"}:
            return None
        if pid is None:
            if not policy.include_profile:
                return None
        else:
            if not policy.include_project or str(pid)!=str(run.project_id):
                return None
            try:
                p=self.svc.workspace.get_project(UUID(str(pid)),actor=run.profile_id)
                if resolve_memory_policy(project=p,project_id=UUID(str(pid))).mode=="off":
                    return None
            except DomainError:
                return None
        return {"run_id":str(source_run),"conversation_id":str(thread),"message_id":str(message_id),
                "role":role,"text":content}

    def allowed(self,run,policy,mode,item):
        if (not policy.allow_read or item.scope==MemoryScope.TEMP or item.status!=MemoryStatus.ACTIVE
                or item.purged or item.forgotten_at or (item.expires_at and item.expires_at<=datetime.now(timezone.utc))
                or item.profile_id!=run.profile_id):
            return False
        if item.project_id is None and not policy.include_profile:
            return False
        if item.project_id is not None and (not policy.include_project or item.project_id!=run.project_id):
            return False
        if item.scope==MemoryScope.THREAD and item.conversation_id!=run.conversation_id:
            return False
        p=item.provenance or {}
        family=provider_family(run.provider or "") if mode=="provider" else None
        if p.get("multi_memory_family") and p["multi_memory_family"]!=family:
            return False
        if mode=="provider" or p.get("run_id") or p.get("source_message_id") or item.origin in {"inferred","reported"}:
            source=self._source(run,policy,p.get("run_id"),p.get("source_message_id"),family)
            quote=p.get("proposal_quote") or p.get("source_span") or item.passage
            return bool(source and quote and quote in source["text"] and
                        (not p.get("conversation_id") or p["conversation_id"]==source["conversation_id"]))
        # A user-authored memory without run provenance is shared only.
        return mode=="shared"

    def recall(self,run,working,query):
        mode=self.mode(working["multi_turn"])
        policy=self.live_policy(run,working)
        working["multi_history_hits"]=[]
        if not policy.allow_read:
            return []
        rows=self.svc.memory.search(actor=run.profile_id,profile_id=run.profile_id,
            project_id=run.project_id,conversation_id=run.conversation_id,query=query,limit=12,
            hybrid=True,statuses=["active"],include_profile=policy.include_profile,
            include_project=policy.include_project,diagnostics=working["memory_retrieval"],
            provider_family=provider_family(run.provider or "") if mode=="provider" else None,
            candidate_filter=lambda item:self.allowed(run,policy,mode,item))
        from double_miroir.app.memory.retrieval import history_requested
        if history_requested(run.goal) and self.svc.memory.historical_recall_allowed(run.profile_id):
            working["multi_history_hits"]=self.history(run,policy,mode,query)
        return filter_memories_for_policy(rows,policy)

    def history(self,run,policy,mode,query):
        family=provider_family(run.provider or "") if mode=="provider" else None
        candidates=self.pg.fetchall("""SELECT DISTINCT r.id,m.id,m.created_at
            FROM runs r JOIN conversations c ON c.id=r.conversation_id
            JOIN conversation_provider_participation p ON p.run_id=r.id
                AND p.profile_id=r.profile_id AND p.conversation_id=c.id
            JOIN messages m ON m.id IN (r.user_message_id,r.assistant_message_id)
            WHERE r.profile_id=%s AND c.profile_id=r.profile_id AND c.id<>%s
              AND c.archived=false AND c.temporary=false AND r.state='COMPLETE'
              AND m.hidden=false AND m.created_at<=%s
              AND ((c.project_id IS NULL AND %s) OR (c.project_id=%s AND %s))
              AND (%s::text IS NULL OR p.provider_family=%s)
            ORDER BY m.created_at DESC LIMIT 300""",
            (str(run.profile_id),str(run.conversation_id),run.created_at,policy.include_profile,
             str(run.project_id) if run.project_id else None,policy.include_project,family,family))
        ranked=[]
        for rid,mid,_ in candidates:
            source=self._source(run,policy,rid,mid,family)
            if not source:
                continue
            score,offset,excerpt=historical_excerpt(query,source["text"])
            if score>=0.34:
                ranked.append((score,{**source,"text":excerpt,"offset":offset,"end":offset+len(excerpt)}))
        ranked.sort(key=lambda x:x[0],reverse=True)
        seen=set(); result=[]
        for _,item in ranked:
            if item["message_id"] not in seen:
                result.append(item);seen.add(item["message_id"])
            if len(result)==4:
                break
        return result

    def before_dispatch(self,run,working):
        mode=self.mode(working["multi_turn"])
        policy=self.live_policy(run,working)
        bio=(working.get("chat_preferences") or {}).get("biography")
        if bio and (not self.live_base(run).include_profile or self.svc.chat_preferences.get(run.profile_id)["biography"]!=bio):
            raise DomainError("Biography revoked or changed")
        for receipt in working.get("memory_recalled",[]):
            item=self.svc.memory.get(UUID(receipt["id"]),actor=run.profile_id)
            if item.version!=receipt["version"] or not self.allowed(run,policy,mode,item):
                raise DomainError("Recalled memory changed or revoked")
        hits=working.get("multi_history_hits") or []
        if hits and not self.svc.memory.historical_recall_allowed(run.profile_id):
            raise DomainError("Historical recall revoked")
        family=provider_family(run.provider or "") if mode=="provider" else None
        for hit in hits:
            source=self._source(run,policy,hit["run_id"],hit["message_id"],family)
            if not source or source["text"][hit["offset"]:hit["end"]]!=hit["text"]:
                raise DomainError("Historical source changed or revoked")

    def extract(self,run,working):
        """Same provider, only actual user text, bounded before terminal receipt.
        Do not repeat an uncertain extraction after a crash.
        """
        mode=self.mode(working["multi_turn"])
        policy=self.live_policy(run,working)
        if not working.get("multi_extract_enabled") or not policy.allow_write or not policy.durable_persist:
            return
        text=str(working.get("raw_user_message") or run.goal)
        if not has_durable_memory_signal(text) or not run.user_message_id or run.cancel_requested:
            return
        family=provider_family(run.provider or "") if mode=="provider" else None
        # A failed/uncertain prior attempt is not automatically repeated.
        key=family or "shared"
        if self.pg.fetchall("""SELECT 1 FROM run_events e JOIN runs r ON r.id=e.run_id
            WHERE r.conversation_id=%s AND r.profile_id=%s AND e.event_type='multi.memory_extract_started'
              AND e.payload->>'anchor_id'=%s AND e.payload->>'family'=%s LIMIT 1""",
            (str(run.conversation_id),str(run.profile_id),str(run.user_message_id),key)):
            return
        provider=self.svc._provider_for_run(run.id)
        turn=working["multi_turn"]
        self.svc.multi_runtime.assert_transport(turn,self.svc.multi_runtime._participant_transport(run.profile_id,turn["participant"]))
        if not provider.pack.capabilities.structured_json:
            return
        params=self.svc.inference.memory_extract
        rendered=MEMORY_EXTRACT_V1.render(exchange=text)
        estimate=prepare_request_body(dialect=provider.pack.tool_dialect,provider=provider.pack.provider,
            model=provider.pack.model,messages=[{"role":"system","content":"Tu extrais uniquement des faits durables en JSON. Chaque citation doit être un énoncé complet, jamais une valeur isolée."},
                {"role":"user","content":rendered}],max_tokens=params.max_tokens,temperature=params.temperature,stream=False)
        usage=self.svc.multi_runtime._usage(run.id)
        rate=float(provider.pack.cost_per_1k_tokens_usd or 0)
        if (usage["cost_usd"] is None or not isfinite(rate) or rate<0 or
                usage["cost_usd"]+(estimate.tokens_est+params.max_tokens)*rate/1000>run.budget.max_cost_usd or
                estimate.tokens_est+params.max_tokens+256>provider.pack.capabilities.context_tokens or run.budget.would_exceed()):
            return
        self.svc.orchestrator.journal.append(run.id,"multi.memory_extract_started",
            payload={"anchor_id":str(run.user_message_id),"family":key})
        self.svc.orchestrator.save_checkpoint(run.id)
        items=extract_memories(provider,exchange=text,params=params,call_port=self.svc.call_port,run_id=run.id)
        records=[e.payload for e in self.svc.events_since(run.id,0) if e.event_type=="run.call_record" and e.payload.get("phase")=="extract"]
        if not records or any(r.get("cost_usd") is None for r in records):
            raise DomainError("Uncertain memory extraction billing")
        with self.svc.lifecycle.thread_lock(run.conversation_id):
            policy=self.live_policy(run,working)
            if self.svc.get_run(run.id).cancel_requested:
                return
            # A project-derived learned item never escapes its project.
            if run.project_id is not None:
                policy=replace(policy,force_project_writes=True)
            writes=commit_extracted(self.svc.memory,actor=run.profile_id,profile_id=run.profile_id,
                project_id=run.project_id,items=items,run_id=run.id,user_message=text,
                user_message_id=run.user_message_id,conversation_id=run.conversation_id,
                source_message_created_at=run.created_at.isoformat(),policy=policy,multi_memory_family=family)
        self.svc.orchestrator.journal.append(run.id,"multi.memory_extract_complete",
            payload={"writes":len(writes),"family":key})
