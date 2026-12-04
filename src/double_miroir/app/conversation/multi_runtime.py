"""Durable, sequential, text-only multi-chat driver (lot 21).
An interrupted or uncertain admission is never repeated automatically.
Only the explicitly consented conversation transcript crosses providers.
"""
from __future__ import annotations

import json
import math
import threading
import time
from uuid import UUID

from double_miroir.adapters.providers.native_controls import explicit_wire, validate_native
from double_miroir.app.conversation.multi_chat import MultiChatConfig
from double_miroir.app.effort.resolve import resolve_effort
from double_miroir.adapters.providers.wire_options import filter_request_options
from double_miroir.domain.entities import Budget, MessageRole
from double_miroir.domain.errors import DomainError, IsolationError, VersionConflictError
from double_miroir.domain.states import TERMINAL_STATES

ACTIVE = ("PREPARING", "RUNNING", "PAUSING", "PAUSED", "STOPPING")
TERMINAL_EVENTS = {"run.completed","run.failed","run.cancelled","run.output_limited","run.budget_exceeded","run.refused"}


class MultiChatRuntime:
    def __init__(self, svc):
        self.svc=svc
        self.pg=getattr(svc.chat_store,"pg",None)
        self._threads=set()
        self._relaunch=set()
        self._guard=threading.Lock()

    def is_multi(self,thread):
        return bool(self.pg and self.pg.fetchall("SELECT 1 FROM multi_chat_cycles WHERE conversation_id=%s LIMIT 1",(str(thread),)))

    def has_active(self,thread):
        return bool(self.pg and self.pg.fetchall("SELECT 1 FROM multi_chat_cycles WHERE conversation_id=%s AND status=ANY(%s) LIMIT 1",(str(thread),list(ACTIVE))))

    def _owner(self,actor,thread):
        if not self.pg:
            raise DomainError("Multi-chat runtime requires PostgreSQL")
        return self.svc.lifecycle.thread(actor,thread)

    def _row(self,actor,thread,cycle):
        self._owner(actor,thread)
        rows=self.pg.fetchall("SELECT revision,status,data FROM multi_chat_cycles WHERE id=%s AND conversation_id=%s AND profile_id=%s",
                              (str(cycle),str(thread),str(actor)))
        if not rows:
            raise DomainError("Cycle not found")
        rev,status,data=rows[0]
        return {"id":str(cycle),"revision":int(rev),"status":status,**(json.loads(data) if isinstance(data,str) else data)}

    def _save(self,actor,thread,row,status=None):
        data={k:v for k,v in row.items() if k not in {"id","revision","status"}}
        rows=self.pg.fetchall("""UPDATE multi_chat_cycles SET revision=revision+1,status=%s,data=%s::jsonb,updated_at=now()
            WHERE id=%s AND conversation_id=%s AND profile_id=%s AND revision=%s RETURNING revision""",
            (status or row["status"],json.dumps(data,ensure_ascii=False),row["id"],str(thread),str(actor),row["revision"]))
        if not rows:
            raise VersionConflictError("Cycle changed; reload")
        return self._row(actor,thread,UUID(row["id"]))

    @staticmethod
    def _identity(tr):
        conn=tr.get("conn")
        pack=tr["pack"]
        return {"provider":pack.provider,"model":pack.model,"dialect":pack.tool_dialect,
                "connection_id":str(conn.id) if conn else None,
                "revision":int(conn.revision) if conn else None,
                "endpoint":(conn.base_url if conn else "") or getattr(tr["prov"],"base_url","") or ""}

    def assert_transport(self,turn,tr):
        if self._identity(tr)!=turn["transport"]:
            raise DomainError("Frozen participant transport changed; start a new cycle")

    @staticmethod
    def participant_preferences(participant,pack):
        settings=participant["settings"]
        native=validate_native(pack,participant["native_settings"],participant["effort"])
        result={k:settings.get(k) for k in ("system_prompt","temperature","max_context_tokens","max_prompt_tokens")}
        for k in ("temperature","max_context_tokens","max_prompt_tokens"):
            if k in native:
                old=result[k]
                result[k]=min(old,native[k]) if old is not None and k!="temperature" else native[k]
        explicit_wire_options=explicit_wire(pack,native)
        effort=filter_request_options(pack,resolve_effort(participant["effort"],provider=pack.provider,model=pack.model).wire,refuse_unsupported=False)
        if result["temperature"] is not None:
            if (not pack.capabilities.supports_temperature or (pack.provider=="anthropic" and result["temperature"]>1)
                or effort.get("thinking") or effort.get("reasoning_effort")
                or (pack.provider=="anthropic" and "top_p" in native)):
                raise DomainError("Participant temperature incompatible with model/effort")
        result.update(native_settings=native,native_wire=explicit_wire_options,biography="")
        return result

    def _participant_transport(self,actor,p):
        tr=self.svc._admit_transport(actor=actor,provider=p["provider"],model=p["model"],
             connection_id=UUID(p["connection_id"]) if p.get("connection_id") else None,effort=p["effort"])
        self.participant_preferences(p,tr["pack"])
        rate=float(tr["pack"].cost_per_1k_tokens_usd or 0)
        if not math.isfinite(rate) or rate<0 or (rate==0 and not tr["pack"].provider.startswith("mock-")):
            raise DomainError("Participant tariff unavailable")
        return tr

    def source_snapshot(self,actor,thread,ids):
        """Only explicit, selected, parsed project attachments; no ambient sources.
        Verify the durable record rather than a potentially stale attachment cache.
        """
        conv=self._owner(actor,thread)
        if not isinstance(ids,list) or len(ids)>32 or len(set(map(str,ids)))!=len(ids):
            raise DomainError("Invalid source selection (maximum 32)")
        if not ids:
            return []
        if not conv.project_id:
            raise DomainError("Document selection requires a project")
        available={str(s.id):s for s in self.svc.project_sources.list_for_project(
            actor=actor,project_id=conv.project_id,selected_only=True)}
        snapshot=[]
        for sid in ids:
            source=available.get(str(sid))
            if not source or source.kind!="attachment" or not source.ref_id:
                raise DomainError("Selected project attachment unavailable")
            rights=(source.metadata or {}).get("rights") or {}
            try:
                rec=self.svc.attachments.store.get(UUID(source.ref_id))
            except (ValueError,TypeError):
                rec=None
            if (not rec or rec.profile_id!=actor or rec.project_id!=conv.project_id or
                rec.revoked_at or rec.parse_status!="ok" or rec.modality in {"image","audio"} or
                not rec.content_hash or str(rights.get("mode") or "read").lower()!="read" or
                str((rec.rights or {}).get("mode") or "read").lower()!="read"):
                raise DomainError("Selected project attachment not readable or parsed")
            snapshot.append({"id":str(source.id),"ref_id":str(rec.id),"hash":rec.content_hash,
                "segment_version":rec.segment_version,"updated_at":rec.updated_at.isoformat(),
                "source_digest":(source.metadata or {}).get("digest")})
        return snapshot

    def assert_sources(self,actor,thread,turn):
        frozen=turn.get("source_snapshot") or []
        if frozen and self.source_snapshot(actor,thread,[s["id"] for s in frozen])!=frozen:
            raise DomainError("Selected document changed or was revoked")
        return [s["id"] for s in frozen]

    def start(self,actor,thread,body,*,launch=True):
        self._owner(actor,thread)
        try:
            cycle=UUID(str(body["cycle_id"]))
            content=body["content"]
            revision=body["config_revision"]
            cap=body["max_cost_usd"]
            selected=body.get("source_ids",[])
            if not isinstance(selected,list) or any(not isinstance(s,str) for s in selected):
                raise ValueError("Invalid document selection")
            if selected and body.get("consent_share_sources") is not True:
                raise DomainError("Explicit document-sharing consent required")
            if not isinstance(content,str) or not content.strip() or len(content)>100000:
                raise ValueError("Invalid user text")
            if type(revision) is not int or type(cap) not in (int,float) or not math.isfinite(cap) or not 0<cap<=100:
                raise ValueError("Invalid revision or cycle cost ceiling")
        except (KeyError,ValueError,TypeError) as exc:
            raise DomainError("Invalid multi-chat start command") from exc
        if body.get("consent_share_transcript") is not True:
            raise DomainError("Explicit consent to share conversation text with configured providers required")
        with self.svc.lifecycle.thread_lock(thread):
            conv=self._owner(actor,thread)
            if conv.archived:
                raise DomainError("Restore conversation before starting a cycle")
            previous=self.pg.fetchall("SELECT 1 FROM multi_chat_cycles WHERE id=%s",(str(cycle),))
            if previous:
                row=self._row(actor,thread,cycle)
                if row["config_revision"]!=revision or row["initial_content"]!=content or row["max_cost_usd"]!=cap or [s["id"] for s in row.get("source_snapshot",[])]!=selected:
                    raise DomainError("Cycle id reused with different command")
                return row
            if self.has_active(thread):
                raise DomainError("Another cycle is active")
            if self.pg.fetchall("SELECT 1 FROM runs WHERE conversation_id=%s AND NOT(state=ANY(%s)) LIMIT 1",
                                 (str(thread),[x.value for x in TERMINAL_STATES])):
                raise DomainError("Finish other runs first")
            if not self.is_multi(thread) and self.svc.workspace.list_messages(thread,actor=actor,include_hidden=True):
                raise DomainError("Start multi-chat in a new empty conversation")
            config=self.svc.multi_chat.get(actor,thread)
            if config["revision"]!=revision:
                raise VersionConflictError("Configuration changed; reload")
            if not config["config"]:
                raise DomainError("Multi-chat configuration required")
            mode=config["config"]["memory"]
            if mode!="fresh" and body.get("consent_share_memory") is not True:
                raise DomainError("Explicit consent to the selected memory policy required")
            sources=self.source_snapshot(actor,thread,selected)
            spec=MultiChatConfig.model_validate(config["config"]).model_dump(mode="json")
            transports={}
            for p in spec["participants"]:
                transports[p["id"]]=self._identity(self._participant_transport(actor,p))
            row={"config_revision":revision,"config":spec,"transports":transports,
                 "initial_content":content,"anchor_id":None,"cursor":0,
                 "steps":[{"index":i,"participant_id":sid,"status":"PENDING","run_id":None} for i,sid in enumerate(spec["order"])],
                 "max_cost_usd":float(cap),"cost_usd":0.0,"reason":None,"interventions":[],
                 "memory_consent":body.get("consent_share_memory") is True,
                 "source_snapshot":sources}
            self.pg.execute("INSERT INTO multi_chat_cycles(id,conversation_id,profile_id,status,data) VALUES(%s,%s,%s,'PREPARING',%s::jsonb)",
                            (str(cycle),str(thread),str(actor),json.dumps(row,ensure_ascii=False)))
            row=self._row(actor,thread,cycle)
            msg=self.svc.workspace.append_message(conversation_id=thread,actor=actor,role=MessageRole.USER,content=content,untrusted=False)
            row["anchor_id"]=str(msg.id)
            row=self._save(actor,thread,row,"RUNNING")
        if launch:
            self.launch(actor,thread,cycle)
        return row

    def attribution(self,actor,thread):
        if not self.is_multi(thread):
            return {}
        self._owner(actor,thread)
        result={}
        for (raw,) in self.pg.fetchall("SELECT data FROM multi_chat_cycles WHERE conversation_id=%s AND profile_id=%s ORDER BY created_at",
                                       (str(thread),str(actor))):
            row=json.loads(raw) if isinstance(raw,str) else raw
            participants={p["id"]:p for p in row["config"]["participants"]}
            for step in row["steps"]:
                if step.get("run_id"):
                    p=participants[step["participant_id"]]
                    result[step["run_id"]]={"participant_id":p["id"],"name":p["name"],"color":p["color"],"step_index":step["index"]}
        return result

    def _transcript(self,actor,thread,anchor_id):
        attribution=self.attribution(actor,thread)
        messages=self.svc.workspace.list_messages(thread,actor=actor)
        out=[]
        anchor=None
        for i,m in enumerate(messages):
            if str(m.id)==anchor_id and m.role==MessageRole.USER:
                anchor=(i,m)
                continue
            if m.role not in {MessageRole.USER,MessageRole.ASSISTANT}:
                continue
            item={"position":i,"message_id":str(m.id),"role":m.role.value,"text":m.content}
            if m.role==MessageRole.ASSISTANT:
                item.update(attribution.get(str(m.run_id),{}))
            out.append(item)
        if anchor is None:
            raise DomainError("Missing real user anchor")
        return anchor,out

    def assert_run_link(self,run,turn):
        row=self._row(run.profile_id,run.conversation_id,UUID(turn["cycle_id"]))
        index=turn["step_index"]
        if index>=len(row["steps"]) or row["steps"][index].get("run_id")!=str(run.id):
            raise DomainError("Multi-chat run has no committed step receipt")

    def _usage(self,run_id):
        records=[e.payload for e in self.svc.events_since(run_id,0) if e.event_type=="run.call_record"]
        keys=("input_tokens","output_tokens","reflection_tokens","cache_read_tokens","cache_write_tokens","cost_usd")
        return {"calls":len(records),**{k:sum(r[k] for r in records) if records and all(r.get(k) is not None for r in records) else None for k in keys}}

    def view(self,actor,thread,cycle):
        row=self._row(actor,thread,cycle)
        totals={}
        for step in row["steps"]:
            if step.get("run_id"):
                usage=self._usage(UUID(step["run_id"]))
                step["usage"]=usage
                bucket=totals.setdefault(step["participant_id"],[])
                bucket.append(usage)
        row["participant_usage"]={sid:{k:sum(v[k] for v in group) if all(v[k] is not None for v in group) else None
                                       for k in group[0]} for sid,group in totals.items()}
        return row

    def overview(self,actor,thread):
        """Read-only cumulative usage across ALL cycles, including retired slots.

        The same run ID is counted only once. An absent/unknown counter is not zero.
        No dispatch, recovery or transport resolution happens on this path.
        """
        from decimal import Decimal
        self._owner(actor,thread)
        latest=self.pg.fetchall("SELECT id FROM multi_chat_cycles WHERE conversation_id=%s AND profile_id=%s ORDER BY created_at DESC,id DESC LIMIT 1",(str(thread),str(actor)))
        rows=self.pg.fetchall("""WITH linked AS (
            SELECT DISTINCT ON (s->>'run_id') s->>'run_id' AS rid,s->>'participant_id' AS sid,p->>'name' AS name,p->>'color' AS color
            FROM multi_chat_cycles c CROSS JOIN LATERAL jsonb_array_elements(c.data->'steps') s
            CROSS JOIN LATERAL jsonb_array_elements(c.data->'config'->'participants') p
            WHERE c.conversation_id=%s AND c.profile_id=%s AND s->>'run_id' IS NOT NULL AND p->>'id'=s->>'participant_id'
            ORDER BY s->>'run_id',c.created_at DESC)
            SELECT l.rid,l.sid,l.name,l.color,e.payload FROM linked l LEFT JOIN run_events e
              ON e.run_id=l.rid::uuid AND e.event_type='run.call_record' ORDER BY l.rid,e.seq""",(str(thread),str(actor)))
        # Only metadata from persisted call receipts. Empty usage from a currently
        # running step remains unknown, even when earlier steps were measured.
        totals={}
        grouped={}
        keys=("input_tokens","output_tokens","reflection_tokens","cache_read_tokens","cache_write_tokens","cost_usd")
        for rid,sid,name,color,payload in rows:
            entry=grouped.setdefault(rid,(sid,name,color,[]))
            if payload is not None:
                entry[3].append(json.loads(payload) if isinstance(payload,str) else payload)
        for sid,name,color,records in grouped.values():
            usage={"calls":len(records),**{k:sum(r[k] for r in records) if records and all(r.get(k) is not None for r in records) else None for k in keys}}
            entry=totals.setdefault(sid,{"name":name,"color":color,"calls":0,"runs":0,**{k:0 for k in keys}})
            entry["runs"]+=1
            for key,value in usage.items():
                entry[key]=entry[key]+value if entry[key] is not None and value is not None else None
        fx=self.svc.chat_preferences.get(actor)
        rate=fx.get("usd_to_eur")
        for entry in totals.values():
            cost=entry["cost_usd"]
            entry["cost_eur"]=str((Decimal(str(cost))*Decimal(str(rate))).quantize(Decimal("0.0001"))) if cost is not None and rate is not None else None
        return {"latest":self.view(actor,thread,UUID(str(latest[0][0]))) if latest else None,
                "participant_usage":totals,"fx_date":str(fx["fx_date"]) if fx.get("fx_date") else None}

    def list(self,actor,thread):
        self._owner(actor,thread)
        return [self.view(actor,thread,UUID(str(r[0]))) for r in self.pg.fetchall(
            "SELECT id FROM multi_chat_cycles WHERE conversation_id=%s AND profile_id=%s ORDER BY created_at DESC LIMIT 50",
            (str(thread),str(actor)))]

    def action(self,actor,thread,cycle,body,*,launch=True):
        self._owner(actor,thread)
        action=body.get("action")
        rid=None
        with self.svc.lifecycle.thread_lock(thread):
            row=self._row(actor,thread,cycle)
            if type(body.get("revision")) is not int or body["revision"]!=row["revision"]:
                raise VersionConflictError("Cycle changed; reload")
            state=row["status"]
            if action=="pause" and state=="RUNNING":
                row=self._save(actor,thread,row,"PAUSING")
            elif action=="stop" and state in ACTIVE:
                step=row["steps"][row["cursor"]] if row["cursor"]<len(row["steps"]) else {}
                rid=step.get("run_id")
                row=self._save(actor,thread,row,"STOPPING" if rid else "STOPPED")
            elif action=="resume" and state in ("PAUSED","RUNNING","PAUSING","STOPPING","PREPARING"):
                if not row.get("anchor_id") or state=="PREPARING":
                    row["reason"]="uncertain_user_anchor_admission"
                    return self._save(actor,thread,row,"FAILED")
                if body.get("intervention") is not None:
                    text=body["intervention"]
                    if state!="PAUSED" or not isinstance(text,str) or not text.strip() or len(text)>100000:
                        raise DomainError("Intervention requires paused cycle and nonempty text")
                    row=self._save(actor,thread,row,"PREPARING")
                    msg=self.svc.workspace.append_message(conversation_id=thread,actor=actor,role=MessageRole.USER,content=text,untrusted=False)
                    row["anchor_id"]=str(msg.id)
                    row["interventions"].append(str(msg.id))
                    row=self._save(actor,thread,row,"RUNNING")
                elif state=="PAUSED":
                    row=self._save(actor,thread,row,"RUNNING")
            else:
                raise DomainError("Invalid cycle action/state")
        if rid:
            self.svc.cancel(UUID(rid))
        if launch and row["status"] in ACTIVE:
            self.launch(actor,thread,cycle)
        return row

    def launch(self,actor,thread,cycle):
        with self._guard:
            if cycle in self._threads:
                self._relaunch.add(cycle)
                return
            self._threads.add(cycle)
        def drive():
            try:
                self.drive(actor,thread,cycle)
            finally:
                with self._guard:
                    self._threads.discard(cycle)
                    again=cycle in self._relaunch
                    self._relaunch.discard(cycle)
                if again:
                    self.launch(actor,thread,cycle)
        threading.Thread(target=drive,name=f"multi-cycle-{cycle}",daemon=True).start()

    def drive(self,actor,thread,cycle):
        # Session-owned DB exclusion: no second driver can admit another speaker.
        with self.svc.chat_store.command_lock("multi-cycle:"+str(cycle)):
            try:
                self._drive(actor,thread,cycle)
            except Exception as exc:
                with self.svc.lifecycle.thread_lock(thread):
                    row=self._row(actor,thread,cycle)
                    if row["status"] in ACTIVE:
                        row["reason"]="driver_error:"+type(exc).__name__
                        step=row["steps"][row["cursor"]] if row["cursor"]<len(row["steps"]) else {}
                        # Keep a linked, possibly live run reconcilable; do not start a later speaker.
                        self._save(actor,thread,row,row["status"] if step.get("run_id") else "FAILED")

    def _drive(self,actor,thread,cycle):
        while True:
            with self.svc.lifecycle.thread_lock(thread):
                row=self._row(actor,thread,cycle)
                state=row["status"]
                if state not in ACTIVE or state=="PAUSED":
                    return
                if state=="PREPARING":
                    row["reason"]="uncertain_user_anchor_admission"
                    self._save(actor,thread,row,"FAILED")
                    return
                index=row["cursor"]
                if index>=len(row["steps"]):
                    self._save(actor,thread,row,"COMPLETE")
                    return
                step=row["steps"][index]
                rid=step["run_id"]
                if not rid:
                    if state=="STOPPING":
                        self._save(actor,thread,row,"STOPPED");return
                    if state=="PAUSING":
                        self._save(actor,thread,row,"PAUSED");return
                    if step["status"]!="PENDING":
                        row["reason"]="uncertain_speaker_admission"
                        self._save(actor,thread,row,"FAILED");return
                    participant=next(p for p in row["config"]["participants"] if p["id"]==step["participant_id"])
                    tr=self._participant_transport(actor,participant)
                    self.assert_transport({"transport":row["transports"][participant["id"]]},tr)
                    anchor,transcript=self._transcript(actor,thread,row["anchor_id"])
                    participant_spent=sum((s.get("usage") or {}).get("cost_usd") or 0 for s in row["steps"][:index]
                                          if s["participant_id"]==participant["id"])
                    remaining=min(row["max_cost_usd"]-row["cost_usd"],participant["max_cost_usd"]-participant_spent)
                    if remaining<=0:
                        row["reason"]="cycle_budget_exhausted"
                        self._save(actor,thread,row,"FAILED");return
                    # Persist uncertain boundary BEFORE any run or external call.
                    step["status"]="ADMITTING"
                    row=self._save(actor,thread,row)
                    turn={"cycle_id":str(cycle),"step_index":index,"participant":participant,
                          "transport":row["transports"][participant["id"]],"anchor_id":row["anchor_id"],
                          "anchor_position":anchor[0],"transcript":transcript,
                          "memory_mode":row["config"]["memory"],"memory_consent":row.get("memory_consent",False),
                          "source_snapshot":row.get("source_snapshot",[])}
                    selected=self.assert_sources(actor,thread,turn)
                    run,_=self.svc._send_message_locked(conversation_id=thread,actor=actor,
                        content=anchor[1].content,provider=participant["provider"],model=participant["model"],
                        connection_id=UUID(participant["connection_id"]) if participant.get("connection_id") else None,
                        effort=participant["effort"],max_output_tokens=participant["max_output_tokens"],
                        source_ids=selected,attachment_ids=[],route="multi_chat",multi_turn=turn,
                        budget=Budget(max_cost_usd=remaining),start_executor=False,
                        idempotency_key=f"multi:{cycle}:{index}")
                    rid=str(run.id)
                    row["steps"][index].update(status="RUNNING",run_id=rid)
                    row=self._save(actor,thread,row)
            # Never hold the conversation lock across provider I/O.
            run_id=UUID(rid)
            if state=="STOPPING":
                self.svc.cancel(run_id)
            self.svc.ensure_executor(run_id)
            deadline=time.monotonic()+660
            while True:
                run=self.svc.get_run(run_id)
                events=self.svc.events_since(run_id,0)
                terminal=next((e for e in reversed(events) if e.event_type in TERMINAL_EVENTS),None)
                if run.state in TERMINAL_STATES and terminal and run.assistant_message_id:
                    break
                if time.monotonic()>=deadline:
                    self.svc.cancel(run_id)
                    # Keep active state; explicit resume may reconcile the terminal receipt.
                    return
                time.sleep(0.05)
            with self.svc.lifecycle.thread_lock(thread):
                row=self._row(actor,thread,cycle)
                if row["status"] not in ACTIVE or row["cursor"]!=index:
                    return
                step=row["steps"][index]
                usage=self._usage(run_id)
                step.update(status=run.state.value,assistant_message_id=str(run.assistant_message_id),usage=usage)
                if usage["cost_usd"] is not None:
                    row["cost_usd"]+=usage["cost_usd"]
                row["cursor"]+=1
                if row["status"]=="STOPPING":
                    self._save(actor,thread,row,"STOPPED");return
                if run.state.value!="COMPLETE" or terminal.event_type!="run.completed" or usage["cost_usd"] is None:
                    row["reason"]="speaker_failed_or_usage_uncertain"
                    self._save(actor,thread,row,"FAILED");return
                participant=next(p for p in row["config"]["participants"] if p["id"]==step["participant_id"])
                spent=sum((s.get("usage") or {}).get("cost_usd") or 0 for s in row["steps"][:row["cursor"]]
                          if s["participant_id"]==participant["id"])
                if row["cost_usd"]>row["max_cost_usd"] or spent>participant["max_cost_usd"]:
                    row["reason"]="cycle_cost_ceiling_exceeded"
                    self._save(actor,thread,row,"FAILED");return
                if row["cursor"]==len(row["steps"]):
                    self._save(actor,thread,row,"COMPLETE");return
                if row["status"]=="PAUSING":
                    self._save(actor,thread,row,"PAUSED");return
                self._save(actor,thread,row,"RUNNING")
