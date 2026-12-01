"""Basic retention policy and export (exploitation hardening)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from double_miroir.domain.entities import AuditEvent, RetentionPolicy
from double_miroir.domain.errors import NotFoundError, PolicyDeniedError


class RetentionService:
    """Retain / purge / export anchors — no silent cross-tenant access."""

    def __init__(self) -> None:
        self._policies: dict[UUID, RetentionPolicy] = {}
        self._records: dict[str, dict[str, Any]] = {}

    def set_policy(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        retain_days: int = 90,
        export_enabled: bool = True,
    ) -> RetentionPolicy:
        if retain_days < 1:
            raise PolicyDeniedError("retain_days must be >= 1")
        # Replace existing for same scope.
        for pid, policy in list(self._policies.items()):
            if policy.profile_id == profile_id and policy.project_id == project_id:
                del self._policies[pid]
        policy = RetentionPolicy(
            profile_id=profile_id,
            project_id=project_id,
            retain_days=retain_days,
            export_enabled=export_enabled,
        )
        self._policies[policy.id] = policy
        return policy

    def get_policy(
        self,
        profile_id: UUID,
        project_id: UUID | None = None,
    ) -> RetentionPolicy:
        for policy in self._policies.values():
            if policy.profile_id == profile_id and policy.project_id == project_id:
                return policy
        raise NotFoundError("No retention policy for scope")

    def put_record(
        self,
        *,
        key: str,
        profile_id: UUID,
        project_id: UUID | None,
        payload: dict[str, Any],
        created_at: datetime | None = None,
    ) -> None:
        self._records[key] = {
            "profile_id": str(profile_id),
            "project_id": str(project_id) if project_id else None,
            "payload": payload,
            "created_at": (created_at or datetime.now(timezone.utc)).isoformat(),
        }

    def purge_expired(self, *, profile_id: UUID, project_id: UUID | None = None) -> int:
        policy = self.get_policy(profile_id, project_id)
        cutoff = datetime.now(timezone.utc) - timedelta(days=policy.retain_days)
        removed = 0
        for key, row in list(self._records.items()):
            if row["profile_id"] != str(profile_id):
                continue
            if (row["project_id"] or None) != (str(project_id) if project_id else None):
                continue
            created = datetime.fromisoformat(row["created_at"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created < cutoff:
                del self._records[key]
                removed += 1
        return removed

    def export(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        audit: list[AuditEvent] | None = None,
    ) -> dict[str, Any]:
        if actor != profile_id:
            raise PolicyDeniedError("Export only allowed for the owning profile")
        try:
            policy = self.get_policy(profile_id, project_id)
        except NotFoundError:
            policy = RetentionPolicy(profile_id=profile_id, project_id=project_id)
        if not policy.export_enabled:
            raise PolicyDeniedError("Export disabled by retention policy")
        rows = [
            row
            for row in self._records.values()
            if row["profile_id"] == str(profile_id)
            and (row["project_id"] or None) == (str(project_id) if project_id else None)
        ]
        bundle = {
            "profile_id": str(profile_id),
            "project_id": str(project_id) if project_id else None,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "records": rows,
            "audit": [
                e.model_dump(mode="json")
                for e in (audit or [])
                if e.actor_profile_id == profile_id
            ],
        }
        # Round-trip through JSON to guarantee export serializability.
        return json.loads(json.dumps(bundle))
