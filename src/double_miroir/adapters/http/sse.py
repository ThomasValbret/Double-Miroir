"""SSE helpers with monotone resume cursor (= RunEvent.seq)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Any

from double_miroir.domain.entities import RunEvent


def format_sse(event: RunEvent) -> str:
    """Encode one RunEvent as an SSE frame. `id` is the resume cursor.

    Event type lives in the JSON body only — default `message` frames keep
    `EventSource.onmessage` working in browsers.
    """
    payload: dict[str, Any] = {
        "id": str(event.id),
        "run_id": str(event.run_id),
        "seq": event.seq,
        "event_type": event.event_type,
        "state": event.state.value if event.state else None,
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }
    data = json.dumps(payload, default=str)
    return f"id: {event.seq}\ndata: {data}\n\n"


def iter_sse(events: Iterable[RunEvent]) -> Iterator[str]:
    for event in events:
        yield format_sse(event)
