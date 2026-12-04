"""Explicit user-owned lifecycle operations. No migration of old evidence."""
from threading import RLock
from uuid import UUID

from double_miroir.domain.errors import DomainError, IsolationError, VersionConflictError
from double_miroir.domain.states import TERMINAL_STATES


class WorkspaceLifecycle:
    def __init__(self,svc):
        self.svc=svc
        self.store=svc.chat_store
        self.pg=getattr(self.store,"pg",None)
        self.lock=RLock()

    def thread_lock(self,thread):
        return self.store.command_lock("thread-lifecycle:"+str(thread)) if self.pg else self.lock

    def project_access(self,actor,project):
        if project is None:
            return
        if self.pg:
            p=self.store.get_project(project)
            if not p or (p.owner_profile_id!=actor and not self.store.is_project_member(project,actor)):
                raise IsolationError("Project not accessible")
        else:
            self.svc.workspace.get_project(project,actor=actor)

    def thread(self,actor,thread):
        conv=self.svc.workspace.get_conversation(thread,actor=actor)
        if conv.profile_id!=actor or conv.temporary:
            raise IsolationError("Only owner of durable thread can manage lifecycle")
        self.project_access(actor,conv.project_id)
        return conv

    def conversation(self,actor,thread,revision,action,project_id=None):
        with self.thread_lock(thread):
            conv=self.thread(actor,thread)
            if type(revision) is not int or revision!=conv.lifecycle_revision:
                raise VersionConflictError("Conversation changed; reload")
            if action not in {"archive","restore","move"}:
                raise DomainError("Invalid conversation action")
            if not self.pg:
                raise DomainError("Durable conversation lifecycle requires PostgreSQL")
            active=self.pg.fetchall("SELECT 1 FROM runs WHERE conversation_id=%s AND NOT(state=ANY(%s)) LIMIT 1",
                (str(thread),[x.value for x in TERMINAL_STATES]))
            if active or self.svc.multi_runtime.has_active(thread):
                raise DomainError("Finish or cancel active runs/cycles first")
            if action=="move":
                self.project_access(actor,project_id)
                checks=("SELECT 1 FROM messages WHERE conversation_id=%s",
                        "SELECT 1 FROM runs WHERE conversation_id=%s",
                        "SELECT 1 FROM memory_items WHERE conversation_id=%s",
                        "SELECT 1 FROM missions WHERE conversation_id=%s",
                        "SELECT 1 FROM chat_thread_preferences WHERE id=%s",
                        "SELECT 1 FROM multi_chat_configurations WHERE conversation_id=%s")
                if any(self.pg.fetchall(q+" LIMIT 1",(str(thread),)) for q in checks):
                    raise DomainError("Only empty threads can move; populated threads require explicit evidence migration")
            else:
                project_id=conv.project_id
            archived=action=="archive" or (conv.archived and action!="restore")
            rows=self.pg.fetchall("""UPDATE conversations SET archived=%s,project_id=%s,
                lifecycle_revision=lifecycle_revision+1 WHERE id=%s AND profile_id=%s
                AND lifecycle_revision=%s RETURNING id""",
                (archived,str(project_id) if project_id else None,str(thread),str(actor),revision))
            if not rows:
                raise VersionConflictError("Conversation changed; reload")
            self.svc.invalidate_compaction_for_profile(actor)
            return self.thread(actor,thread)

    def memory(self,actor,mid,body):
        item=self.svc.memory.get(mid,actor=actor)
        self.project_access(actor,item.project_id)
        if item.scope.value == "thread" and item.conversation_id:
            self.thread(actor,item.conversation_id)
        action=body.get("action")
        project=None
        thread=None
        scope=body.get("scope")
        if action=="move":
            if scope not in {"profile","project","thread"}:
                raise DomainError("Invalid destination scope")
            project=UUID(str(body["project_id"])) if body.get("project_id") else None
            thread=UUID(str(body["conversation_id"])) if body.get("conversation_id") else None
            if thread:
                conv=self.thread(actor,thread)
                if conv.archived:
                    raise DomainError("Restore the destination thread first")
                if project is not None and project!=conv.project_id:
                    raise IsolationError("Thread project mismatch")
                project=conv.project_id
            self.project_access(actor,project)
            origin=(item.provenance or {}).get("original_location") or {}
            source_project=origin.get("project_id") or (str(item.project_id) if item.project_id else None)
            source_derived=bool(item.passage or item.origin in {"inferred","reported"} or
                any(k in (item.provenance or {}) for k in ("source_message_id","source_span","run_id","conversation_id","source_id")))
            if source_derived and source_project and str(project)!=source_project:
                raise IsolationError("Source-derived memory cannot leave its source project")
            if item.scope.value=="thread" and item.conversation_id!=thread and source_derived:
                raise IsolationError("Source-derived thread memory cannot change its source thread")
        return self.svc.memory.lifecycle(mid,actor=actor,version=body.get("version"),action=action,
            scope=scope,project_id=project,conversation_id=thread)
