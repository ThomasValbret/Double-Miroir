"""POST /v1/turns façade — same harness as the SPA chat path."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.modalities.parts import (
    apply_vision_to_messages,
    normalize_parts,
    plan_modalities,
)
from double_miroir.domain.errors import DomainError, NotFoundError
from double_miroir.domain.states import TERMINAL_STATES, RunState


class TurnService:
    """Thin API layer: typed parts → ConversationService.send_message."""

    def __init__(self, conversation: Any) -> None:
        self.svc = conversation

    def create_turn(
        self,
        *,
        actor: UUID,
        content: str | None = None,
        parts: list[dict[str, Any]] | None = None,
        attachment_ids: list[UUID] | None = None,
        conversation_id: UUID | None = None,
        project_id: UUID | None = None,
        source_ids: list[UUID | str] | None = None,
        title: str | None = None,
        provider: str = "mock-alpha",
        model: str = "",
        effort: str = "auto",
        connection_id: UUID | None = None,
        max_output_tokens: int | str | None = None,
        idempotency_key: str | None = None,
        api_token: Any | None = None,
        temporary: bool = False,
    ) -> dict[str, Any]:
        if api_token is not None:
            self.svc.api_tokens.assert_scope(
                api_token,
                conversation_id=conversation_id,
                project_id=project_id,
                source_ids=source_ids or [],
                effort=effort,
                max_output_tokens=max_output_tokens,
                provider=provider,
                model=model,
                connection_id=connection_id,
            )

        # Resolve vision capability before planning (connection-aware).
        vision_capable = self._vision_capable(
            actor=actor,
            provider=provider,
            model=model,
            connection_id=connection_id,
        )
        typed = normalize_parts(
            content=content,
            parts=parts,
            attachment_ids=attachment_ids,
        )
        plan = plan_modalities(
            typed,
            attachments=self.svc.attachments,
            actor=actor,
            vision_capable=vision_capable,
        )

        # Idempotence before creating a new thread: same key → replay without
        # double conversation creation. Fingerprint conflict still raised in send.
        if idempotency_key and conversation_id is None:
            prior = self.svc._commands.get_command(idempotency_key)  # noqa: SLF001
            if prior is not None:
                conversation_id = prior["conversation_id"]

        if conversation_id is None:
            conv = self.svc.create_conversation(
                profile_id=actor,
                project_id=project_id,
                title=title or "API turn",
                temporary=bool(temporary),
            )
            conversation_id = conv.id
        else:
            conv = self.svc.workspace.get_conversation(conversation_id, actor=actor)
            if project_id and conv.project_id and conv.project_id != project_id:
                raise DomainError("conversation does not belong to project_id")
            if temporary and not getattr(conv, "temporary", False):
                raise DomainError("temporary contract requires a temporary conversation")

        # Shared ConversationService admission (verbatim text + typed parts).
        # Start executor only after vision_* is stashed — otherwise SYNTHESIZE can
        # race ahead of create_turn and miss native image parts (CI flake).
        run, user_msg = self.svc.send_message(
            conversation_id=conversation_id,
            actor=actor,
            content=plan.text,
            provider=provider,
            model=model,
            effort=effort,
            connection_id=connection_id,
            idempotency_key=idempotency_key,
            start_executor=False,
            attachment_ids=plan.attachment_ids or None,
            source_ids=source_ids,
            max_output_tokens=max_output_tokens,
            route="turn",
        )
        working = self.svc.orchestrator.working_memory(run.id)
        # An idempotent retry must not rewrite a live or completed run.
        if run.state not in TERMINAL_STATES and run.state.value=="INTAKE" and not working.get("api_turn"):
            working["modality_plan"] = plan.to_dict()
            # ConversationService already froze the admitted selection, including [].
            working["api_turn"] = True
            # Apply native vision parts onto frozen provider messages once assembled.
            working["vision_parts"] = [
                p.to_dict() | {"data_b64": p.data_b64, "mime_type": p.mime_type}
                for p in plan.parts
                if p.type == "image" and plan.vision_mode == "native"
            ]
            working["vision_mode"] = plan.vision_mode
            working["audio_mode"] = plan.audio_mode
            self.svc.orchestrator.save_checkpoint(run.id)
        self.svc.ensure_executor(run.id)
        return {
            "turn_id": str(run.id),
            "run_id": str(run.id),
            "conversation_id": str(conversation_id),
            "user_message_id": str(user_msg.id),
            "state": run.state.value if hasattr(run.state, "value") else str(run.state),
            "stream_url": f"/v1/turns/{run.id}/events",
            "status_url": f"/v1/turns/{run.id}",
            "temporary": bool(getattr(conv, "temporary", False)),
            "modalities": {
                "vision": plan.vision_mode,
                "audio": plan.audio_mode,
                "notes": plan.notes,
            },
            "idempotency_key": idempotency_key,
        }

    def assert_token_on_resolved(
        self, turn_id: UUID, *, actor: UUID, api_token: Any | None = None
    ) -> Any:
        """Re-check api token against the resolved plan (not just create kwargs)."""
        run = self.svc.assert_run_access(turn_id, actor=actor)
        if api_token is None:
            return run
        working = self.svc.orchestrator.working_memory(run.id)
        self.svc.api_tokens.assert_scope(
            api_token,
            conversation_id=run.conversation_id,
            project_id=run.project_id,
            source_ids=[UUID(str(s)) for s in (working.get("source_ids") or [])],
            effort=working.get("effort") or "auto",
            max_output_tokens=working.get("max_output_tokens_request"),
            provider=run.provider,
            model=run.model,
            connection_id=(
                UUID(str(working["connection_id"]))
                if working.get("connection_id")
                else None
            ),
        )
        return run

    def get_turn(
        self, turn_id: UUID, *, actor: UUID, api_token: Any | None = None
    ) -> dict[str, Any]:
        run = self.assert_token_on_resolved(turn_id, actor=actor, api_token=api_token)
        working = self.svc.orchestrator.working_memory(run.id)
        payload: dict[str, Any] = {
            "turn_id": str(run.id),
            "run_id": str(run.id),
            "conversation_id": str(run.conversation_id),
            "state": run.state.value if hasattr(run.state, "value") else str(run.state),
            "provider": run.provider,
            "model": run.model,
            "stream_url": f"/v1/turns/{run.id}/events",
            "modalities": {
                "vision": working.get("vision_mode")
                or (working.get("modality_plan") or {}).get("vision_mode")
                or "none",
                "audio": working.get("audio_mode")
                or (working.get("modality_plan") or {}).get("audio_mode")
                or "none",
            },
        }
        if working.get("documentary_report") is not None:
            payload["documentary"]=self.svc.documentary_status(run.id,actor=actor)["report"]
        if run.state in TERMINAL_STATES:
            payload["result"] = self.structured_result(run.id, actor=actor)
        return payload

    def structured_result(self, turn_id: UUID, *, actor: UUID) -> dict[str, Any]:
        run = self.svc.assert_run_access(turn_id, actor=actor)
        working = self.svc.orchestrator.working_memory(run.id)
        locked = working.get("locked_inference") or {}
        active = working.get("active_pack") or {}
        messages = self.svc.list_messages(run.conversation_id, actor=actor)
        assistant_text = ""
        for m in reversed(messages):
            if m.run_id == run.id and m.role.value == "assistant":
                assistant_text = m.content
                break
        refs = []
        try:
            refs = self.svc.citations_for_run(run.id, actor=actor)
        except Exception:
            refs = []
        files: list[dict[str, Any]] = []
        seen_files: set[str] = set()
        for aid in working.get("attachment_ids") or []:
            try:
                rec = self.svc.attachments.get(UUID(str(aid)), actor=actor)
                files.append(
                    {
                        "attachment_id": str(rec.id),
                        "filename": rec.filename,
                        "format": rec.format,
                        "content_type": rec.content_type,
                        "byte_size": rec.byte_size,
                        "content_hash": rec.content_hash,
                        "download_url": (
                            f"/v1/turns/{run.id}/files/{rec.id}/download"
                        ),
                    }
                )
                seen_files.add(str(rec.id))
            except Exception:
                continue
        # Exec-produced assets linked to this run via provenance.
        try:
            for rec in self.svc.attachments.list(actor=actor, profile_id=actor):
                if str(rec.id) in seen_files:
                    continue
                prov = getattr(rec, "provenance", None) or {}
                if str(prov.get("run_id") or "") != str(run.id):
                    continue
                files.append(
                    {
                        "attachment_id": str(rec.id),
                        "filename": rec.filename,
                        "format": rec.format,
                        "content_type": rec.content_type,
                        "byte_size": rec.byte_size,
                        "content_hash": rec.content_hash,
                        "produced_by_run": True,
                        "download_url": (
                            f"/v1/turns/{run.id}/files/{rec.id}/download"
                        ),
                    }
                )
        except Exception:
            pass
        gen = working.get("generation_budget") or {}
        budget = getattr(run, "budget", None)
        counters = {
            "input_tokens": gen.get("input_tokens") or locked.get("input_tokens"),
            "output_tokens": gen.get("output_tokens") or locked.get("output_tokens"),
            "context_tokens": locked.get("context_tokens") or active.get("context_tokens"),
            "steps_used": getattr(budget, "steps_used", None) if budget else None,
            "tool_calls": len(working.get("tool_receipts") or working.get("tool_calls") or []),
            "events": self.svc.orchestrator.journal.last_seq(run.id),
        }
        outcome = working.get("generation_outcome") or {}
        return {
            "effective_model": {
                "provider": run.provider,
                "model": run.model,
                "connection_id": working.get("connection_id"),
                "connection_revision": working.get("connection_revision"),
                "effort": locked.get("effort") or working.get("effort"),
                "wire_id": f"{run.provider}::{run.model}",
            },
            "text": assistant_text,
            "references": refs,
            "files": files,
            "counters": counters,
            "outcome": outcome or {"state": run.state.value if hasattr(run.state, "value") else str(run.state)},
            "modalities": {
                "vision": working.get("vision_mode")
                or (working.get("modality_plan") or {}).get("vision_mode")
                or "none",
                "audio": working.get("audio_mode")
                or (working.get("modality_plan") or {}).get("audio_mode")
                or "none",
                "notes": (working.get("modality_plan") or {}).get("notes") or [],
            },
            "provider_request_hash": working.get("provider_request_hash"),
            "context_assembly_hash": working.get("context_assembly_hash"),
        }

    def cancel(
        self, turn_id: UUID, *, actor: UUID, api_token: Any | None = None
    ) -> dict[str, Any]:
        self.assert_token_on_resolved(turn_id, actor=actor, api_token=api_token)
        run = self.svc.cancel(turn_id)
        self.svc.ensure_executor(turn_id)
        return {
            "turn_id": str(run.id),
            "state": run.state.value if hasattr(run.state, "value") else str(run.state),
        }

    def _vision_capable(
        self,
        *,
        actor: UUID,
        provider: str,
        model: str,
        connection_id: UUID | None,
    ) -> bool:
        try:
            conn, kind, wire_model = self.svc.connections.resolve_wire(
                provider=provider,
                model=model,
                connection_id=connection_id,
                profile_id=actor,
            )
            if conn is not None:
                from double_miroir.app.connections.materialize import materialize_provider

                prov = materialize_provider(self.svc.connections, conn, model=wire_model)
            else:
                prov = self.svc.gateway.resolve(kind, model=wire_model)
            return bool(prov.pack.capabilities.vision)
        except Exception:
            return False


def inject_vision_after_assemble(working: dict[str, Any]) -> None:
    """Mutate working['provider_messages'] when native vision parts were staged."""
    if working.get("vision_mode") != "native":
        return
    raw_parts = working.get("vision_parts") or []
    if not raw_parts:
        return
    from double_miroir.app.modalities.parts import ContentPart

    parts = [
        ContentPart(
            type="image",
            data_b64=str(p.get("data_b64") or ""),
            mime_type=str(p.get("mime_type") or "image/png"),
            attachment_id=UUID(str(p["attachment_id"])) if p.get("attachment_id") else None,
            filename=str(p.get("filename") or ""),
        )
        for p in raw_parts
        if p.get("data_b64")
    ]
    if not parts:
        return
    messages = list(working.get("provider_messages") or [])
    text = str(working.get("raw_user_message") or working.get("goal") or "")
    working["provider_messages"] = apply_vision_to_messages(
        messages,
        text=text,
        image_parts=parts,
        vision_mode="native",
    )
    # Drop bulky b64 from working after injection (keep digests in modality_plan).
    working["vision_parts"] = [
        {k: v for k, v in p.items() if k != "data_b64"} | {"has_data": True}
        for p in raw_parts
    ]
