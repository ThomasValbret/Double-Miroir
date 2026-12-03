"""URL de projet = source révisée (capture, digest, provenance) — étape 11.1.2.

Une URL changée ou inaccessible n'écrase pas silencieusement les captures
précédentes : chaque capture est une révision distincte.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx

from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@dataclass
class UrlCapture:
    id: UUID
    profile_id: UUID
    project_id: UUID
    uri: str
    revision: int
    digest: str
    captured_at: datetime
    status: str  # ok | unreachable | revoked | empty
    text: str = ""
    content_type: str = ""
    last_modified: str | None = None
    byte_size: int = 0
    provenance: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "profile_id": str(self.profile_id),
            "project_id": str(self.project_id),
            "uri": self.uri,
            "revision": self.revision,
            "digest": self.digest,
            "captured_at": self.captured_at.isoformat(),
            "status": self.status,
            "content_type": self.content_type,
            "last_modified": self.last_modified,
            "byte_size": self.byte_size,
            "provenance": self.provenance,
            "error": self.error,
            "text_preview": (self.text or "")[:240],
            "source_id": f"url:{self.project_id}:{self.revision}:{self.digest[:12]}",
        }

    def as_corpus_item(self) -> dict[str, Any]:
        source_id = f"url:{self.project_id}:{self.revision}:{self.digest[:12]}"
        return {
            "path": self.uri,
            "title": f"url-v{self.revision}:{self.uri}",
            "text": self.text if self.status == "ok" else "",
            "source_id": source_id,
            "metadata": {
                "kind": "url",
                "uri": self.uri,
                "revision": self.revision,
                "digest": self.digest,
                "captured_at": self.captured_at.isoformat(),
                "status": self.status,
                "content_type": self.content_type,
                "last_modified": self.last_modified,
                "provenance": dict(self.provenance),
                "unreadable": self.status != "ok",
                "error": self.error,
            },
        }


class ProjectUrlCaptureService:
    """Capture and version project URLs without silent overwrite of prior digests."""

    def __init__(self, *, timeout: float = 5.0, max_bytes: int = 1_000_000) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._captures: dict[UUID, UrlCapture] = {}
        # project_id -> ordered revision numbers
        self._by_project: dict[UUID, list[UUID]] = {}

    def next_revision(self, project_id: UUID) -> int:
        return len(self._by_project.get(project_id, [])) + 1

    def list_for_project(
        self, *, actor: UUID, project_id: UUID, include_revoked: bool = False
    ) -> list[UrlCapture]:
        rows = []
        for cid in self._by_project.get(project_id, []):
            cap = self._captures[cid]
            if cap.profile_id != actor:
                raise IsolationError("Cross-profile URL capture access denied")
            if not include_revoked and cap.status == "revoked":
                continue
            rows.append(cap)
        return rows

    def get(self, capture_id: UUID, *, actor: UUID) -> UrlCapture:
        try:
            cap = self._captures[capture_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown URL capture {capture_id}") from exc
        if cap.profile_id != actor:
            raise IsolationError("Cross-profile URL capture access denied")
        return cap

    def capture(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID,
        uri: str,
        fetch: bool = True,
        inline_text: str | None = None,
        allow_provider_send: bool = False,
    ) -> UrlCapture:
        if actor != profile_id:
            raise IsolationError("URL capture ACL: actor must equal profile_id")
        uri = (uri or "").strip()
        if not uri:
            raise PolicyDeniedError("URL projet vide")
        revision = self.next_revision(project_id)
        captured_at = _utcnow()
        provenance = {
            "origin": "project-url",
            "capture_method": "inline" if inline_text is not None else "http",
            "allow_provider_send": bool(allow_provider_send),
            "machine": "server",
        }

        if inline_text is not None:
            raw = inline_text.encode("utf-8", errors="replace")
            digest = _digest(raw)
            cap = UrlCapture(
                id=uuid4(),
                profile_id=profile_id,
                project_id=project_id,
                uri=uri,
                revision=revision,
                digest=digest,
                captured_at=captured_at,
                status="ok" if inline_text.strip() else "empty",
                text=inline_text,
                content_type="text/plain",
                byte_size=len(raw),
                provenance=provenance,
            )
            return self._store(cap)

        if not fetch:
            # Record URI-only revision (no body) — still a durable version slot.
            digest = _digest(f"uri-only:{uri}:{revision}".encode())
            cap = UrlCapture(
                id=uuid4(),
                profile_id=profile_id,
                project_id=project_id,
                uri=uri,
                revision=revision,
                digest=digest,
                captured_at=captured_at,
                status="empty",
                provenance={**provenance, "capture_method": "uri-only"},
                error="no_fetch",
            )
            return self._store(cap)

        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                resp = client.get(uri)
                raw = resp.content[: self.max_bytes]
                digest = _digest(raw)
                text = ""
                ctype = str(resp.headers.get("content-type") or "")
                if resp.status_code >= 400:
                    status = "unreachable"
                    err = f"http_{resp.status_code}"
                else:
                    try:
                        text = raw.decode("utf-8")
                        status = "ok" if text.strip() else "empty"
                        err = ""
                    except UnicodeDecodeError:
                        status = "empty"
                        err = "binary_or_non_utf8"
                        text = ""
                cap = UrlCapture(
                    id=uuid4(),
                    profile_id=profile_id,
                    project_id=project_id,
                    uri=str(resp.url) if resp.url else uri,
                    revision=revision,
                    digest=digest,
                    captured_at=captured_at,
                    status=status,
                    text=text,
                    content_type=ctype,
                    last_modified=resp.headers.get("last-modified"),
                    byte_size=len(raw),
                    provenance={
                        **provenance,
                        "request_uri": uri,
                        "final_uri": str(resp.url) if resp.url else uri,
                        "status_code": resp.status_code,
                    },
                    error=err,
                )
                return self._store(cap)
        except Exception as exc:  # noqa: BLE001 — capture failure is a revision
            digest = _digest(f"unreachable:{uri}:{revision}:{exc}".encode())
            cap = UrlCapture(
                id=uuid4(),
                profile_id=profile_id,
                project_id=project_id,
                uri=uri,
                revision=revision,
                digest=digest,
                captured_at=captured_at,
                status="unreachable",
                provenance=provenance,
                error=str(exc)[:300],
            )
            return self._store(cap)

    def revoke(self, capture_id: UUID, *, actor: UUID) -> UrlCapture:
        cap = self.get(capture_id, actor=actor)
        cap.status = "revoked"
        self._captures[capture_id] = cap
        return cap

    def latest_ok(self, *, actor: UUID, project_id: UUID) -> UrlCapture | None:
        rows = self.list_for_project(actor=actor, project_id=project_id)
        for cap in reversed(rows):
            if cap.status == "ok":
                return cap
        return None

    def _store(self, cap: UrlCapture) -> UrlCapture:
        self._captures[cap.id] = cap
        self._by_project.setdefault(cap.project_id, []).append(cap.id)
        return cap
