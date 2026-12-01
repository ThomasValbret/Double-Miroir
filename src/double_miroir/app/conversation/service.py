"""Conversation service: messages, prompt compile, provider stream, RunEvents."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

from double_miroir.adapters.persistence.workspace import WorkspaceStore
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.prompt.compiler import PromptCompiler
from double_miroir.app.run.orchestrator import RunOrchestrator
from double_miroir.domain.entities import (
    Budget,
    Conversation,
    Message,
    MessageRole,
    Profile,
    Project,
    PromptPackage,
    Run,
    RunEvent,
)
from double_miroir.domain.errors import DomainError, NotFoundError
from double_miroir.domain.states import RunState, TERMINAL_STATES


_PRE_STREAM = (RunState.CONTEXTUALIZE, RunState.PLAN, RunState.SYNTHESIZE)
_POST_STREAM = (RunState.FINAL_VERIFY, RunState.COMMIT_MEMORY, RunState.COMPLETE)


class ConversationService:
    """Vertical slice: isolated workspace + orchestrator + provider gateway."""

    def __init__(
        self,
        *,
        workspace: WorkspaceStore | None = None,
        orchestrator: RunOrchestrator | None = None,
        gateway: ProviderGateway | None = None,
        compiler: PromptCompiler | None = None,
    ) -> None:
        self.workspace = workspace or WorkspaceStore()
        self.orchestrator = orchestrator or RunOrchestrator()
        self.gateway = gateway or ProviderGateway()
        self.compiler = compiler or PromptCompiler()
        self._packages: dict[UUID, PromptPackage] = {}
        self._stream_buffers: dict[UUID, str] = {}
        self._token_stream_done: set[UUID] = set()

    # --- bootstrap helpers ---------------------------------------------------

    def bootstrap_profile(
        self,
        *,
        email: str,
        display_name: str,
        instructions: str = "",
    ) -> tuple[Profile, UUID]:
        account = self.workspace.create_account(email)
        profile = self.workspace.create_profile(
            account_id=account.id,
            display_name=display_name,
            instructions=instructions,
        )
        return profile, account.id

    def create_project(
        self,
        *,
        owner_profile_id: UUID,
        name: str,
        instructions: str = "",
    ) -> Project:
        return self.workspace.create_project(
            owner_profile_id=owner_profile_id,
            name=name,
            instructions=instructions,
        )

    def create_conversation(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        title: str = "",
    ) -> Conversation:
        return self.workspace.create_conversation(
            profile_id=profile_id,
            project_id=project_id,
            title=title,
        )

    # --- messaging / runs ----------------------------------------------------

    def send_message(
        self,
        *,
        conversation_id: UUID,
        actor: UUID,
        content: str,
        provider: str = "mock-alpha",
        budget: Budget | None = None,
    ) -> tuple[Run, Message]:
        """Persist user message, create run, bind provider, compile prompts."""
        conv = self.workspace.get_conversation(conversation_id, actor=actor)
        user_msg = self.workspace.append_message(
            conversation_id=conversation_id,
            actor=actor,
            role=MessageRole.USER,
            content=content,
            untrusted=False,
        )
        profile = self.workspace.get_profile(conv.profile_id)
        project = (
            self.workspace.get_project(conv.project_id, actor=actor)
            if conv.project_id
            else None
        )
        history = [
            m
            for m in self.workspace.list_messages(conversation_id, actor=actor)
            if m.id != user_msg.id
        ]

        prov = self.gateway.get(provider)
        package = self.compiler.compile(
            provider=prov.pack.provider,
            model=prov.pack.model,
            provider_adaptation=prov.pack.prompt_adaptation,
            goal=content,
            profile=profile,
            project=project,
            history=history,
            current_message=content,
        )
        self._packages[package.id] = package

        run = self.orchestrator.create_run(
            conversation_id=conv.id,
            profile_id=conv.profile_id,
            project_id=conv.project_id,
            goal=content,
            budget=budget,
        )
        self.gateway.bind_run(run.id, provider)
        versions = {layer.layer.value: layer.version for layer in package.layers}
        run = run.model_copy(
            update={
                "provider": prov.pack.provider,
                "model": prov.pack.model,
                "prompt_package_id": package.id,
                "instruction_versions": versions,
                "user_message_id": user_msg.id,
            }
        )
        run = self.orchestrator.update_run(run)
        self.orchestrator.journal.append(
            run.id,
            "run.prompt_compiled",
            state=run.state,
            payload={
                "prompt_package_id": str(package.id),
                "prompt_hash": package.prompt_hash,
                "instruction_versions": versions,
                "provider": prov.pack.provider,
                "model": prov.pack.model,
            },
        )
        self.orchestrator.working_memory(run.id)["prompt_package_id"] = str(package.id)
        user_msg = self.workspace.update_message(
            conversation_id,
            user_msg.id,
            actor=actor,
            run_id=run.id,
        )
        return run, user_msg

    def stream_run(self, run_id: UUID) -> Iterator[RunEvent]:
        """Advance ReAct + stream provider tokens. Safe to resume mid-run."""
        run = self.orchestrator.get(run_id)
        if run.state in TERMINAL_STATES:
            return

        package_id = run.prompt_package_id
        if package_id is None or package_id not in self._packages:
            raise DomainError(f"Missing prompt package for run {run_id}")
        package = self._packages[package_id]
        provider = self.gateway.provider_for_run(run_id)
        rendered = PromptCompiler.render_for_provider(package)

        # Advance up to SYNTHESIZE if needed.
        for target in _PRE_STREAM:
            run = self.orchestrator.get(run_id)
            if run.state in TERMINAL_STATES:
                self._finalize_assistant_message(run_id)
                return
            if run.cancel_requested:
                yield from self._cancel_now(run_id)
                return
            if run.state is target:
                continue
            # Only advance if target is a legal next step from current.
            from double_miroir.domain.states import allowed_transitions

            if target not in allowed_transitions(run.state):
                continue
            self.orchestrator.advance(run_id, target)
            yield self._latest_transition_event(run_id, target)

        run = self.orchestrator.get(run_id)
        if run.state in TERMINAL_STATES:
            self._finalize_assistant_message(run_id)
            return

        # Token stream once (resume after disconnect replays journal; does not re-call provider).
        if run_id not in self._token_stream_done and run.state is RunState.SYNTHESIZE:
            already = any(
                e.event_type in {"message.token", "message.token_done"}
                for e in self.orchestrator.journal.list_events(run_id)
            )
            if already:
                parts = [
                    str(e.payload.get("text", ""))
                    for e in self.orchestrator.journal.list_events(run_id)
                    if e.event_type == "message.token"
                ]
                self._stream_buffers[run_id] = "".join(parts)
            else:
                parts: list[str] = []
                cancelled = False
                for chunk in provider.stream(
                    rendered,
                    cancel_check=lambda: self.orchestrator.get(run_id).cancel_requested,
                ):
                    if self.orchestrator.get(run_id).cancel_requested:
                        cancelled = True
                        break
                    if chunk.done:
                        yield self.orchestrator.journal.append(
                            run_id,
                            "message.token_done",
                            state=RunState.SYNTHESIZE,
                            payload={"usage": chunk.usage},
                        )
                        break
                    parts.append(chunk.text)
                    yield self.orchestrator.journal.append(
                        run_id,
                        "message.token",
                        state=RunState.SYNTHESIZE,
                        payload={"text": chunk.text, "index": chunk.index},
                    )
                self._stream_buffers[run_id] = "".join(parts)
                if cancelled or self.orchestrator.get(run_id).cancel_requested:
                    yield from self._cancel_now(run_id)
                    return
            self._token_stream_done.add(run_id)

        for target in _POST_STREAM:
            run = self.orchestrator.get(run_id)
            if run.state in TERMINAL_STATES:
                break
            if run.cancel_requested:
                yield from self._cancel_now(run_id)
                return
            from double_miroir.domain.states import allowed_transitions

            if target not in allowed_transitions(run.state):
                continue
            self.orchestrator.advance(run_id, target)
            yield self._latest_transition_event(run_id, target)

        self._finalize_assistant_message(run_id)

    def events_since(self, run_id: UUID, cursor: int = 0) -> list[RunEvent]:
        """Return journal events with seq > cursor (SSE resume)."""
        self.orchestrator.get(run_id)
        return [e for e in self.orchestrator.journal.list_events(run_id) if e.seq > cursor]

    def cancel(self, run_id: UUID) -> Run:
        return self.orchestrator.request_cancel(run_id)

    def resume(self, run_id: UUID, checkpoint_id: str | None = None) -> Run:
        """Resume from portable checkpoint; provider remains the locked one."""
        run = self.orchestrator.resume(run_id, checkpoint_id=checkpoint_id)
        # Clear cancel flag on explicit resume so work can continue.
        if run.cancel_requested and run.state not in TERMINAL_STATES:
            run = run.model_copy(update={"cancel_requested": False})
            run = self.orchestrator.update_run(run)
        if run.provider:
            self.gateway.bind_run(run.id, run.provider)
        return run

    def get_run(self, run_id: UUID) -> Run:
        return self.orchestrator.get(run_id)

    def list_messages(self, conversation_id: UUID, *, actor: UUID) -> list[Message]:
        return self.workspace.list_messages(conversation_id, actor=actor)

    def _latest_transition_event(self, run_id: UUID, state: RunState) -> RunEvent:
        events = self.orchestrator.journal.list_events(run_id)
        for event in reversed(events):
            if event.event_type == "run.transition" and event.state == state:
                return event
        return events[-1]

    def _cancel_now(self, run_id: UUID) -> Iterator[RunEvent]:
        run = self.orchestrator.get(run_id)
        if run.state not in TERMINAL_STATES:
            self.orchestrator.advance(run_id, RunState.CANCELLED, reason="cancel_requested")
            yield self.orchestrator.journal.list_events(run_id)[-1]
        self._finalize_assistant_message(run_id)

    def _finalize_assistant_message(self, run_id: UUID) -> Message | None:
        run = self.orchestrator.get(run_id)
        text = self._stream_buffers.get(run_id, "")
        if run.assistant_message_id is not None:
            return None
        try:
            msg = self.workspace.append_message(
                conversation_id=run.conversation_id,
                actor=run.profile_id,
                role=MessageRole.ASSISTANT,
                content=text,
                untrusted=False,
                run_id=run.id,
                run_event_seq=self.orchestrator.journal.last_seq(run.id),
            )
        except NotFoundError:
            return None
        run = run.model_copy(update={"assistant_message_id": msg.id})
        self.orchestrator.update_run(run)
        self.orchestrator.journal.append(
            run.id,
            "message.assistant_committed",
            state=run.state,
            payload={"message_id": str(msg.id), "chars": len(text)},
        )
        return msg

    def snapshot(self) -> dict[str, Any]:
        return {
            "providers": [p.provider for p in self.gateway.list_packs()],
            "runs": len(getattr(self.orchestrator, "_runs")),
        }
