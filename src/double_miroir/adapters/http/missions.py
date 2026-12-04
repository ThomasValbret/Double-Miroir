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
                elif action == "accept":
                    body = await request.json()
                    result = await run_in_threadpool(svc.accept, actor, mid,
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
        Route("/missions/{mission_id}/{action}", endpoint, methods=["POST"]),
    ]
