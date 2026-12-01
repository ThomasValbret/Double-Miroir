"""Quotas and rate limiting — policy-enforced, not model-negotiable."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID

from double_miroir.domain.entities import QuotaBucket
from double_miroir.domain.errors import BudgetExceededError, PolicyDeniedError


@dataclass
class RateLimiter:
    """Sliding-window rate limiter keyed by profile (and optional route)."""

    max_events: int = 30
    window_seconds: float = 60.0
    _events: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def _key(self, profile_id: UUID, *, route: str = "default") -> str:
        return f"{profile_id}:{route}"

    def check(self, profile_id: UUID, *, route: str = "default") -> None:
        key = self._key(profile_id, route=route)
        now = time.monotonic()
        q = self._events[key]
        cutoff = now - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.max_events:
            raise PolicyDeniedError(
                f"Rate limit exceeded for {route}: {self.max_events}/{self.window_seconds}s"
            )

    def hit(self, profile_id: UUID, *, route: str = "default") -> None:
        self.check(profile_id, route=route)
        self._events[self._key(profile_id, route=route)].append(time.monotonic())


class QuotaService:
    """Per-profile request/cost quotas with rolling windows."""

    def __init__(self) -> None:
        self._buckets: dict[UUID, QuotaBucket] = {}
        self.rate_limiter = RateLimiter()

    def ensure_bucket(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        max_requests: int = 100,
        max_cost_usd: float = 10.0,
        window_seconds: int = 3600,
    ) -> QuotaBucket:
        for bucket in self._buckets.values():
            if bucket.profile_id == profile_id and bucket.project_id == project_id:
                return self._maybe_roll(bucket)
        bucket = QuotaBucket(
            profile_id=profile_id,
            project_id=project_id,
            max_requests=max_requests,
            max_cost_usd=max_cost_usd,
            window_seconds=window_seconds,
        )
        self._buckets[bucket.id] = bucket
        return bucket

    def _maybe_roll(self, bucket: QuotaBucket) -> QuotaBucket:
        now = datetime.now(timezone.utc)
        started = bucket.window_started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed = (now - started).total_seconds()
        if elapsed >= bucket.window_seconds:
            bucket = bucket.model_copy(
                update={
                    "requests_used": 0,
                    "cost_usd_used": 0.0,
                    "window_started_at": now,
                }
            )
            self._buckets[bucket.id] = bucket
        return bucket

    def _find(self, profile_id: UUID, project_id: UUID | None) -> QuotaBucket:
        for bucket in self._buckets.values():
            if bucket.profile_id == profile_id and bucket.project_id == project_id:
                return self._maybe_roll(bucket)
        return self.ensure_bucket(profile_id, project_id=project_id)

    def consume(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        cost_usd: float = 0.0,
        route: str = "run",
    ) -> QuotaBucket:
        self.rate_limiter.hit(profile_id, route=route)
        bucket = self._find(profile_id, project_id)
        if bucket.requests_used + 1 > bucket.max_requests:
            raise BudgetExceededError(
                f"Request quota exceeded ({bucket.max_requests}/{bucket.window_seconds}s)"
            )
        if bucket.cost_usd_used + cost_usd > bucket.max_cost_usd:
            raise BudgetExceededError(
                f"Cost quota exceeded (max {bucket.max_cost_usd} USD)"
            )
        bucket = bucket.model_copy(
            update={
                "requests_used": bucket.requests_used + 1,
                "cost_usd_used": bucket.cost_usd_used + cost_usd,
            }
        )
        self._buckets[bucket.id] = bucket
        return bucket

    def snapshot(self, profile_id: UUID, project_id: UUID | None = None) -> QuotaBucket:
        return self._find(profile_id, project_id)
