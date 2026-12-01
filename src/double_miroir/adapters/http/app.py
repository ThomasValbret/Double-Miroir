"""Minimal Starlette HTTP API wired to ConversationService + orchestrator."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from double_miroir.adapters.http.sse import format_sse
from double_miroir.app.conversation.service import ConversationService
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError


def _json_error(exc: Exception, status: int) -> JSONResponse:
    return JSONResponse({"error": str(exc), "type": type(exc).__name__}, status_code=status)


def create_app(service: ConversationService | None = None) -> Starlette:
    svc = service or ConversationService()

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, **svc.snapshot()})

    async def list_providers(_: Request) -> JSONResponse:
        packs = [
            {
                "provider": p.provider,
                "model": p.model,
                "capabilities": {
                    "streaming": p.capabilities.streaming,
                    "tools": p.capabilities.tools,
                    "structured_json": p.capabilities.structured_json,
                    "context_tokens": p.capabilities.context_tokens,
                },
                "resume_strategy": p.resume_strategy,
            }
            for p in svc.gateway.list_packs()
        ]
        return JSONResponse({"providers": packs})

    async def create_profile(request: Request) -> Response:
        body = await request.json()
        try:
            profile, account_id = svc.bootstrap_profile(
                email=body["email"],
                display_name=body["display_name"],
                instructions=body.get("instructions", ""),
            )
        except (KeyError, DomainError) as exc:
            return _json_error(exc, 400)
        return JSONResponse(
            {
                "account_id": str(account_id),
                "profile": profile.model_dump(mode="json"),
            },
            status_code=201,
        )

    async def create_project(request: Request) -> Response:
        body = await request.json()
        try:
            project = svc.create_project(
                owner_profile_id=UUID(body["owner_profile_id"]),
                name=body["name"],
                instructions=body.get("instructions", ""),
            )
        except (KeyError, ValueError, DomainError) as exc:
            status = 404 if isinstance(exc, NotFoundError) else 400
            if isinstance(exc, IsolationError):
                status = 403
            return _json_error(exc, status)
        return JSONResponse(project.model_dump(mode="json"), status_code=201)

    async def create_conversation(request: Request) -> Response:
        body = await request.json()
        try:
            project_id = UUID(body["project_id"]) if body.get("project_id") else None
            conv = svc.create_conversation(
                profile_id=UUID(body["profile_id"]),
                project_id=project_id,
                title=body.get("title", ""),
            )
        except (KeyError, ValueError, DomainError) as exc:
            status = 403 if isinstance(exc, IsolationError) else 400
            if isinstance(exc, NotFoundError):
                status = 404
            return _json_error(exc, status)
        return JSONResponse(conv.model_dump(mode="json"), status_code=201)

    async def post_message(request: Request) -> Response:
        conversation_id = UUID(request.path_params["conversation_id"])
        body = await request.json()
        try:
            actor = UUID(body["profile_id"])
            run, user_msg = svc.send_message(
                conversation_id=conversation_id,
                actor=actor,
                content=body["content"],
                provider=body.get("provider", "mock-alpha"),
            )
        except (KeyError, ValueError, DomainError) as exc:
            status = 403 if isinstance(exc, IsolationError) else 400
            if isinstance(exc, NotFoundError):
                status = 404
            return _json_error(exc, status)
        return JSONResponse(
            {
                "run": run.model_dump(mode="json"),
                "user_message": user_msg.model_dump(mode="json"),
                "stream_url": f"/runs/{run.id}/events",
            },
            status_code=201,
        )

    async def list_messages(request: Request) -> Response:
        conversation_id = UUID(request.path_params["conversation_id"])
        actor_raw = request.query_params.get("profile_id")
        if not actor_raw:
            return _json_error(DomainError("profile_id query required"), 400)
        try:
            messages = svc.list_messages(conversation_id, actor=UUID(actor_raw))
        except (ValueError, DomainError) as exc:
            status = 403 if isinstance(exc, IsolationError) else 400
            if isinstance(exc, NotFoundError):
                status = 404
            return _json_error(exc, status)
        return JSONResponse({"messages": [m.model_dump(mode="json") for m in messages]})

    async def get_run(request: Request) -> Response:
        run_id = UUID(request.path_params["run_id"])
        try:
            run = svc.get_run(run_id)
        except DomainError as exc:
            return _json_error(exc, 404)
        return JSONResponse(run.model_dump(mode="json"))

    async def stream_events(request: Request) -> Response:
        run_id = UUID(request.path_params["run_id"])
        cursor_raw = request.query_params.get("cursor") or request.headers.get(
            "Last-Event-ID", "0"
        )
        try:
            cursor = int(cursor_raw)
        except ValueError:
            return _json_error(DomainError("invalid cursor"), 400)

        try:
            svc.get_run(run_id)
        except DomainError as exc:
            return _json_error(exc, 404)

        def event_stream() -> Any:
            from double_miroir.domain.states import TERMINAL_STATES

            emitted: set[int] = set()
            for event in svc.events_since(run_id, cursor):
                emitted.add(event.seq)
                yield format_sse(event)

            run = svc.get_run(run_id)
            if run.state not in TERMINAL_STATES:
                for event in svc.stream_run(run_id):
                    if event.seq > cursor and event.seq not in emitted:
                        emitted.add(event.seq)
                        yield format_sse(event)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    async def cancel_run(request: Request) -> Response:
        run_id = UUID(request.path_params["run_id"])
        try:
            run = svc.cancel(run_id)
        except DomainError as exc:
            return _json_error(exc, 404)
        return JSONResponse(run.model_dump(mode="json"))

    async def resume_run(request: Request) -> Response:
        run_id = UUID(request.path_params["run_id"])
        body: dict[str, Any] = {}
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                body = await request.json()
            except json.JSONDecodeError:
                body = {}
        try:
            run = svc.resume(run_id, checkpoint_id=body.get("checkpoint_id"))
        except DomainError as exc:
            return _json_error(exc, 400)
        return JSONResponse(run.model_dump(mode="json"))

    routes = [
        Route("/health", health),
        Route("/providers", list_providers),
        Route("/profiles", create_profile, methods=["POST"]),
        Route("/projects", create_project, methods=["POST"]),
        Route("/conversations", create_conversation, methods=["POST"]),
        Route(
            "/conversations/{conversation_id}/messages",
            post_message,
            methods=["POST"],
        ),
        Route(
            "/conversations/{conversation_id}/messages",
            list_messages,
            methods=["GET"],
        ),
        Route("/runs/{run_id}", get_run),
        Route("/runs/{run_id}/events", stream_events),
        Route("/runs/{run_id}/cancel", cancel_run, methods=["POST"]),
        Route("/runs/{run_id}/resume", resume_run, methods=["POST"]),
    ]

    app = Starlette(routes=routes)
    app.state.service = svc
    return app
