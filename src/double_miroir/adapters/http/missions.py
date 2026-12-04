"""Authenticated mission endpoints; no API-token privilege expansion."""
from uuid import UUID

from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError, VersionConflictError


def mission_routes(service, require_session):
    async def endpoint(request):
        try:
            actor = require_session(request, service).profile_id
        except DomainError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        try:
            svc = MissionService(service)
            mid = UUID(request.path_params["mission_id"]) if "mission_id" in request.path_params else None
            if request.method == "GET":
                if mid is None:
                    result = await run_in_threadpool(svc.list, actor)
                    return JSONResponse([m.model_dump(mode="json") for m in result])
                if "run_id" in request.path_params:
                    result = await run_in_threadpool(inspect_run, svc, actor, mid, UUID(request.path_params["run_id"]),
                        include_trace=request.query_params.get("summary") != "1")
                    return JSONResponse(result)
                if request.url.path.endswith("/results"):
                    result = await run_in_threadpool(svc.result_manifest, actor, mid)
                    return JSONResponse(result)
                result = await run_in_threadpool(svc.get, actor, mid)
            elif mid is None:
                spec = MissionSpec.model_validate(await request.json())
                result = await run_in_threadpool(svc.create, actor, spec)
                return JSONResponse(result.model_dump(mode="json"), status_code=201)
            else:
                action = request.path_params["action"]
                if action == "advance":
                    result = await run_in_threadpool(svc.tick, actor, mid)
                elif action == "drive":
                    body = await request.json()
                    result = await run_in_threadpool(svc.drive, actor, mid,
                                                     max_runs=int(body.get("max_runs", 1)))
                elif action in {"propose", "approve-plan", "specialist", "review"}:
                    body = await request.json()
                    method = {"propose": svc.propose, "approve-plan": svc.approve_plan,
                              "specialist": svc.specialist, "review": svc.review}[action]
                    if action == "review":
                        result = await run_in_threadpool(method, actor, mid, int(body["revision"]),
                                                         objective_index=body.get("objective_index"))
                    else:
                        result = await run_in_threadpool(method, actor, mid, int(body["revision"]))
                elif action in {"accept", "reject"}:
                    body = await request.json()
                    method = svc.accept if action == "accept" else svc.reject
                    result = await run_in_threadpool(method, actor, mid,
                                                     int(body["revision"]), str(body["note"]),
                                                     objective_index=body.get("objective_index"))
                elif action == "revise":
                    body = await request.json()
                    plan = [Objective.model_validate(o) for o in body["objectives"]]
                    result = await run_in_threadpool(svc.revise, actor, mid, int(body["revision"]), plan)
                elif action == "schedule":
                    body = await request.json()
                    result = await run_in_threadpool(svc.set_schedule, actor, mid,
                        int(body["revision"]), body["enabled"])
                elif action == "cancel":
                    result = await run_in_threadpool(svc.cancel, actor, mid)
                else:
                    return JSONResponse({"error": "Unknown mission action"}, status_code=404)
            return JSONResponse(result.model_dump(mode="json"))
        except (DomainError, ValueError, KeyError, TypeError, ValidationError) as exc:
            status = (404 if isinstance(exc, NotFoundError) else 403 if isinstance(exc, IsolationError)
                      else 409 if isinstance(exc, VersionConflictError) else 400)
            return JSONResponse({"error": str(exc), "type": type(exc).__name__}, status_code=status)

    return [
        Route("/missions", endpoint, methods=["GET", "POST"]),
        Route("/missions/{mission_id}", endpoint, methods=["GET"]),
        Route("/missions/{mission_id}/results", endpoint, methods=["GET"], name="mission_results"),
        Route("/missions/{mission_id}/runs/{run_id}", endpoint, methods=["GET"]),
        Route("/missions/{mission_id}/{action}", endpoint, methods=["POST"]),
    ]


def inspect_run(svc, actor, mid, rid, *, include_trace=True):
    """Read-only supervisor trace. Unlike SSE, never ensure an executor."""
    mission = svc.get(actor, mid)
    if rid not in mission.run_ids:
        raise NotFoundError("Run not linked to this mission")
    run = svc._run(mission, rid)
    summary = {"run_id": str(rid), "state": run.state.value, "provider": run.provider,
               "model": run.model, "budget": run.budget.model_dump(mode="json")}
    if not include_trace:
        return summary
    # No opaque provider messages, prompt internals or raw tool inputs.
    events = svc.service.events_since(rid)
    trace = []
    for e in events:
        if e.event_type in {"message.token", "message.token_done"}:
            continue
        row = {"seq": e.seq, "type": e.event_type,
               "state": e.state.value if e.state else None}
        if e.event_type == "tool.observation":
            row.update(tool=str(e.payload.get("tool") or "")[:120],
                       ok=bool(e.payload.get("ok")), refused=bool(e.payload.get("refused")))
        trace.append(row)
    message = svc._message(mission, run)
    return {**summary,
            "events": trace[-100:], "event_count": len(trace),
            "candidate": ({"message_id": str(message.id), "excerpt": message.content[:12000],
                           "truncated": len(message.content) > 12000} if message else None)}
