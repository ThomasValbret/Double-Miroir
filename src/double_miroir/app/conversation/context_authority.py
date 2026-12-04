"""Live authorization at inference boundaries, not a second context builder.

The admitted policy is an upper bound. A tighter live scope, revoked source,
disabled transport or changed admitted item blocks further model dispatch.
An already transmitted request cannot be recalled.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import UUID

from double_miroir.app.memory.policy import resolve_memory_policy, filter_memories_for_policy
from double_miroir.domain.entities import MemoryScope, MemoryStatus
from double_miroir.domain.errors import DomainError


def message_digest(message):
    # The role and exact content matter; attaching a run ID or citation metadata
    # to the same visible message does not change the authorized transcript.
    return hashlib.sha256(json.dumps([message.role.value,message.content],
        ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


class ContextAuthority:
    def __init__(self, service):
        self.svc = service

    def _deny(self, run, phase, reason):
        self.svc.orchestrator.journal.append(run.id, "run.context_authority_denied",
            state=run.state, payload={"phase": phase, "reason": reason})
        raise DomainError("Context authorization changed: " + reason)

    def policy(self, run, working, phase):
        try:
            conv = self.svc.workspace.get_conversation(run.conversation_id, actor=run.profile_id)
            project = self.svc.workspace.get_project(run.project_id, actor=run.profile_id) if run.project_id else None
        except DomainError:
            self._deny(run, phase, "thread_or_project_unavailable")
        if conv.archived or conv.profile_id != run.profile_id or conv.project_id != run.project_id:
            self._deny(run, phase, "thread_scope_changed")
        if working.get("multi_turn"):
            return self.svc.multi_memory.live_policy(run, working)
        frozen = (working.get("locked_inference") or {}).get("memory_policy") or working.get("memory_policy")
        if not frozen:
            self._deny(run, phase, "missing_admitted_policy")
        policy = resolve_memory_policy(project_id=run.project_id,
            memory_policy=frozen.get("mode"), temporary=bool(frozen.get("temporary")))
        current = resolve_memory_policy(project=project, project_id=run.project_id, temporary=conv.temporary)
        if (any(getattr(policy,k) and not getattr(current,k) for k in
                ("allow_read","allow_write","include_profile","include_project","durable_persist"))
                or (current.force_project_writes and policy.allow_write and not policy.force_project_writes)):
            self._deny(run, phase, "project_memory_policy_narrowed")
        return policy

    def _memory_receipt(self, run, policy, receipt, phase):
        try:
            item = self.svc.memory.get(UUID(str(receipt["id"])), actor=run.profile_id)
        except (DomainError, KeyError, ValueError):
            self._deny(run, phase, "memory_unavailable")
        if (item.status is not MemoryStatus.ACTIVE or item.purged or item.forgotten_at
                or item.version != receipt.get("version")
                or (item.expires_at and item.expires_at <= datetime.now(timezone.utc))
                or (item.scope in {MemoryScope.THREAD,MemoryScope.TEMP} and item.conversation_id != run.conversation_id)
                or item.project_id not in {None,run.project_id}
                or not filter_memories_for_policy([item], policy)
                or (item.provenance or {}).get("multi_memory_family")):
            self._deny(run, phase, "memory_changed_or_revoked")

    def _historical_receipt(self, run, policy, receipt, phase):
        if not policy.allow_read or not self.svc.memory.historical_recall_allowed(run.profile_id):
            self._deny(run, phase, "historical_recall_revoked")
        try:
            cid = UUID(receipt["conversation_id"])
            conv = self.svc.workspace.get_conversation(cid, actor=run.profile_id)
            if (conv.profile_id != run.profile_id or conv.archived or conv.temporary
                    or self.svc.multi_runtime.is_multi(cid)
                    or (conv.project_id is None and not policy.include_profile)
                    or (conv.project_id is not None and
                        (not policy.include_project or conv.project_id != run.project_id))):
                self._deny(run, phase, "historical_scope_changed")
            msg = next((m for m in self.svc.workspace.list_messages(cid, actor=run.profile_id)
                        if str(m.id) == receipt["message_id"]), None)
            if (not msg or msg.hidden or msg.profile_id != run.profile_id
                    or msg.content[receipt["offset"]:receipt["end"]] != receipt["text"]):
                self._deny(run, phase, "historical_message_changed")
        except (DomainError, KeyError, ValueError, TypeError):
            self._deny(run, phase, "historical_source_unavailable")

    def connection(self, run, working, phase):
        if not working.get("connection_id"):
            return
        try:
            conn = self.svc.connections.get(UUID(str(working["connection_id"])))
        except (DomainError, ValueError):
            self._deny(run, phase, "connection_unavailable")
        if (not conn.enabled or conn.profile_id not in {None,run.profile_id}
                or conn.revision != working.get("connection_revision")
                or conn.base_url != (working.get("connection_identity") or {}).get("endpoint",conn.base_url)):
            self._deny(run, phase, "connection_changed_or_disabled")

    def check(self, run, working, phase):
        policy = self.policy(run, working, phase)
        self.connection(run, working, phase)
        if working.get("multi_turn"):
            self.svc.multi_memory.before_dispatch(run, working)
            self.svc.multi_runtime.assert_sources(run.profile_id, run.conversation_id, working["multi_turn"])
            return policy
        digests = (working.get("transcript_snapshot") or {}).get("message_digests")
        if digests is not None:
            current = {str(m.id):message_digest(m) for m in
                       self.svc.workspace.list_messages(run.conversation_id,actor=run.profile_id)
                       if str(m.id) in digests}
            if current != digests:
                self._deny(run, phase, "transcript_changed_or_hidden")
        bio = (working.get("chat_preferences") or {}).get("biography")
        if bio and (not policy.include_profile or self.svc.chat_preferences.get(run.profile_id)["biography"] != bio):
            self._deny(run, phase, "biography_changed_or_revoked")
        for receipt in list(working.get("memory_recalled") or []) + list(working.get("tool_memory_receipts") or []):
            self._memory_receipt(run, policy, receipt, phase)
        for receipt in working.get("tool_history_receipts") or []:
            self._historical_receipt(run, policy, receipt, phase)
        # Recheck the public selection, not only its resolved corpus aliases.
        if working.get("source_ids"):
            try:
                ids, revisions = self.svc._resolve_source_revisions(actor=run.profile_id,
                    project_id=run.project_id, source_ids=working.get("source_selection", working["source_ids"]))
            except DomainError:
                self._deny(run, phase, "source_authority_unavailable")
            if set(ids) != set(working["source_ids"]) or set(revisions) != set(working.get("source_revisions") or []):
                self._deny(run, phase, "source_selection_changed")
        # Attachment metadata must come from the authoritative store (including
        # a legacy attachment reference resolved as a corpus source).
        direct = list(working.get("attachment_ids") or [])
        for raw in dict.fromkeys(direct + list(working.get("source_ids") or [])):
            try:
                aid = UUID(str(raw))
            except ValueError:
                continue
            rec = self.svc.attachments.store.get(aid)
            if rec is None and raw not in direct:
                continue  # non-attachment corpus/remote reference
            if (rec is None or rec.revoked_at or rec.profile_id != run.profile_id
                    or rec.project_id not in {None,run.project_id}
                    or str((rec.rights or {}).get("mode") or "read").lower() in {"deny","none","forbidden","blocked"}):
                self._deny(run, phase, "attachment_changed_or_revoked")
        if direct:
            actual = self.svc._attachment_command_digests(actor=run.profile_id, attachment_ids=[UUID(x) for x in direct])
            if actual != working.get("attachment_digests", actual):
                self._deny(run, phase, "attachment_digest_changed")
        return policy
