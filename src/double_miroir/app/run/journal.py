"""Durable run event journal with monotonic sequence numbers."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from double_miroir.domain.entities import RunEvent
from double_miroir.domain.states import RunState


class JournalStore(Protocol):
    def next_seq(self, run_id: UUID) -> int: ...

    def append(self, event: RunEvent) -> RunEvent: ...

    def list_events(self, run_id: UUID) -> list[RunEvent]: ...


class InMemoryJournalStore:
    """Process-local journal for tests and boot without PostgreSQL."""

    def __init__(self) -> None:
        self._seq: dict[UUID, int] = {}
        self._events: dict[UUID, list[RunEvent]] = {}

    def next_seq(self, run_id: UUID) -> int:
        current = self._seq.get(run_id, 0) + 1
        self._seq[run_id] = current
        return current

    def append(self, event: RunEvent) -> RunEvent:
        self._events.setdefault(event.run_id, []).append(event)
        return event

    def list_events(self, run_id: UUID) -> list[RunEvent]:
        return list(self._events.get(run_id, []))


class PostgresJournalStore:
    """Journal backed by PostgreSQL run_events (atomic seq via FOR UPDATE)."""

    def __init__(self, chat_store: object) -> None:
        self._store = chat_store
        self._cache: dict[UUID, list[RunEvent]] = {}

    def next_seq(self, run_id: UUID) -> int:
        return int(self._store.next_event_seq(run_id))

    def append(self, event: RunEvent) -> RunEvent:
        # Chat store reallocates seq inside the same INSERT transaction.
        stored = self._store.append_event(event)
        self._cache.setdefault(stored.run_id, []).append(stored)
        return stored

    def list_events(self, run_id: UUID) -> list[RunEvent]:
        events = self._store.list_events(run_id)
        self._cache[run_id] = list(events)
        return list(events)


class EventJournal:
    """Append-only monotone sequence of RunEvents."""

    def __init__(self, store: JournalStore | None = None) -> None:
        self._store = store or InMemoryJournalStore()

    def append(
        self,
        run_id: UUID,
        event_type: str,
        *,
        state: RunState | None = None,
        payload: dict | None = None,
    ) -> RunEvent:
        # Provisional seq=0 — durable stores assign the real seq atomically
        # inside append (avoids next_seq→insert races across processes).
        if isinstance(self._store, InMemoryJournalStore):
            seq = self._store.next_seq(run_id)
        else:
            seq = 0
        event = RunEvent(
            run_id=run_id,
            seq=seq,
            event_type=event_type,
            state=state,
            payload=payload or {},
        )
        return self._store.append(event)

    def list_events(self, run_id: UUID) -> list[RunEvent]:
        return self._store.list_events(run_id)

    def last_seq(self, run_id: UUID) -> int:
        events = self.list_events(run_id)
        return events[-1].seq if events else 0
