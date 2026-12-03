"""Bounded structured-output helpers (Partie II §9.5).

Invalid JSON → explicit fallback state. Never authorize tools or memory writes
from a malformed payload.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal


ParseKind = Literal["object", "array"]


@dataclass(frozen=True)
class StructuredParse:
    ok: bool
    data: Any
    reason: str = ""

    @property
    def refused(self) -> bool:
        return not self.ok


def parse_structured_json(
    text: str,
    *,
    kind: ParseKind = "object",
) -> StructuredParse:
    """Parse model JSON with a bounded fallback (empty object/list + reason)."""
    raw = (text or "").strip()
    if not raw:
        return StructuredParse(ok=False, data={} if kind == "object" else [], reason="empty")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        pattern = r"\{.*\}" if kind == "object" else r"\[.*\]"
        match = re.search(pattern, raw, flags=re.DOTALL)
        if not match:
            return StructuredParse(
                ok=False,
                data={} if kind == "object" else [],
                reason="invalid_json",
            )
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return StructuredParse(
                ok=False,
                data={} if kind == "object" else [],
                reason="invalid_json",
            )
    if kind == "object" and not isinstance(data, dict):
        return StructuredParse(ok=False, data={}, reason="wrong_shape")
    if kind == "array" and not isinstance(data, list):
        return StructuredParse(ok=False, data=[], reason="wrong_shape")
    return StructuredParse(ok=True, data=data, reason="")
