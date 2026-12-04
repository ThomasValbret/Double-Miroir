"""Opt-in operator process for durable mission scheduling.

No automatic start in the HTTP server. The database is the queue; a restart
scans the same durable slots. Do not retry missing or uncertain commands.
"""
from __future__ import annotations

from uuid import UUID

from double_miroir.domain.errors import DomainError
from double_miroir.app.run.missions import MissionService


def schedule_page(svc: MissionService, *, after: UUID | None = None,
                  limit: int = 16, max_runs: int = 4):
    if not 1 <= limit <= 100 or not 1 <= max_runs <= 16:
        raise DomainError("Invalid scheduler page or run limit")
    # UUID keyset paging avoids a permanent front-of-queue wait at a human gate.
    rows = svc.pg.fetchall(
        "SELECT profile_id,id FROM missions WHERE "
        "((snapshot->>'schedule_enabled'='true' AND snapshot->>'status' IN ('ready','running','review')) "
        "OR (snapshot->>'dag_cancel_requested'='true' AND snapshot->>'status'='cancelling')) "
        "AND (%s::uuid IS NULL OR id > %s::uuid) ORDER BY id LIMIT %s",
        (str(after) if after else None, str(after) if after else None, limit))
    reports = []
    for actor, mid in rows:
        actor, mid = UUID(str(actor)), UUID(str(mid))
        try:
            mission = svc.get(actor, mid)
            if not mission.spec.dag_parallelism:
                continue
            # Recheck opt-in under the mission lock, not only in the scan.
            result = svc.dag_drive(actor, mid, max_runs=max_runs, scheduled=True)
            reports.append({"mission_id": str(mid), "status": result.status,
                            "revision": result.revision, "accepted": len(result.acquired)})
        except DomainError as exc:
            # One inaccessible or conflicted mission must not starve others.
            # Do not log user content or provider diagnostics.
            reports.append({"mission_id": str(mid), "error": type(exc).__name__})
    return (UUID(str(rows[-1][1])) if len(rows) == limit else None), reports
