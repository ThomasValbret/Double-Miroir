"""Adaptateurs distants Notion / Drive — pagination, curseurs, fixtures, live ouvert.

Sans compte : protocole couvert par fixtures + statut `live_qualification=open`.
Avec auth : lecture bornée, curseur de reprise, révocation de session.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.connectors.runtime_state import serialized_connector, state_lock, atomic_connector
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Fixtures for protocol coverage when live credentials are absent.
NOTION_FIXTURES: list[dict[str, Any]] = [
    {
        "id": "fixture-page-alpha",
        "title": "Fixture Notion Alpha",
        "text": "ALPHA_TOKEN=42\nProtocole pagination et reprise.\nKEY=10",
        "uri": "notion://fixture/fixture-page-alpha",
        "has_more": False,
        "next_cursor": None,
    },
    {
        "id": "fixture-page-beta",
        "title": "Fixture Notion Beta",
        "text": "BETA_PROOF=secret-last\nKEY=99\nContradiction volontaire pour couverture.",
        "uri": "notion://fixture/fixture-page-beta",
        "has_more": False,
        "next_cursor": None,
    },
]


@dataclass
class RemoteAdapterStatus:
    provider: str
    available: bool
    auth_present: bool
    detail: str
    scopes: list[str] = field(default_factory=list)
    live_qualification: str = "closed"  # open | closed | passed
    mode: str = "live"  # live | fixtures | unconfigured

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "available": self.available,
            "auth_present": self.auth_present,
            "detail": self.detail,
            "scopes": self.scopes,
            "live_qualification": self.live_qualification,
            "mode": self.mode,
        }


@dataclass
class RemoteDocument:
    id: str
    title: str
    text: str
    uri: str
    provider: str
    revision: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "text": self.text,
            "uri": self.uri,
            "provider": self.provider,
            "revision": self.revision or self.metadata.get("revision") or "",
            "metadata": self.metadata,
        }


@dataclass
class RemoteSyncSession:
    id: UUID
    profile_id: UUID
    provider: str
    project_id: UUID | None = None
    cursor: str = "0"
    status: str = "active"  # active | revoked
    page_ids: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=_utcnow)
    revoked_at: datetime | None = None
    mode: str = "fixtures"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "profile_id": str(self.profile_id),
            "provider": self.provider,
            "project_id": str(self.project_id) if self.project_id else None,
            "cursor": self.cursor,
            "status": self.status,
            "page_ids": list(self.page_ids),
            "mode": self.mode,
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


def _doc_revision(text: str, *, page_id: str) -> str:
    digest = hashlib.sha256(f"{page_id}:{text}".encode("utf-8")).hexdigest()
    return digest[:24]


class NotionReadAdapter:
    """Read-only Notion pages — live if NOTION_API_KEY, else fixtures."""

    def __init__(self) -> None:
        self.api_key = (os.environ.get("NOTION_API_KEY") or "").strip()
        self.version = os.environ.get("NOTION_VERSION") or "2022-06-28"
        self.page_size = max(1, min(int(os.environ.get("NOTION_PAGE_SIZE") or "50"), 100))

    def status(self) -> RemoteAdapterStatus:
        if not self.api_key:
            return RemoteAdapterStatus(
                provider="notion",
                available=True,
                auth_present=False,
                detail=(
                    "NOTION_API_KEY absent — protocole couvert par fixtures ; "
                    "qualification live ouverte."
                ),
                scopes=["notion.pages.readonly"],
                live_qualification="open",
                mode="fixtures",
            )
        return RemoteAdapterStatus(
            provider="notion",
            available=True,
            auth_present=True,
            detail="NOTION_API_KEY détectée — lecture pages possible (live)",
            scopes=["notion.pages.readonly"],
            live_qualification="passed" if os.environ.get("DM_NOTION_LIVE_OK") == "1" else "open",
            mode="live",
        )

    def list_page_ids(self, explicit: list[str] | None = None) -> list[str]:
        if explicit:
            return [p.strip() for p in explicit if p.strip()]
        env_ids = [
            p.strip()
            for p in (os.environ.get("NOTION_PAGE_IDS") or "").split(",")
            if p.strip()
        ]
        if env_ids:
            return env_ids
        if self.api_key:
            return []
        return [f["id"] for f in NOTION_FIXTURES]

    def fetch_pages(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        page_ids: list[str] | None = None,
        start_cursor: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Paginated fetch. Returns documents + next_cursor + mode."""
        if actor != profile_id:
            raise IsolationError("Notion ACL: actor must equal profile_id")
        st = self.status()
        ids = self.list_page_ids(page_ids)
        try:
            start = max(0, int(start_cursor or "0"))
        except ValueError:
            start = 0
        soft = max(1, min(int(limit), 50))
        window = ids[start : start + soft]
        if st.mode == "fixtures" or not self.api_key:
            docs = self._fixture_docs(window)
            next_cursor = str(start + len(window)) if start + len(window) < len(ids) else None
            return {
                "ok": True,
                "provider": "notion",
                "mode": "fixtures",
                "documents": [d.to_dict() for d in docs],
                "cursor_before": str(start),
                "next_cursor": next_cursor,
                "truncated": next_cursor is not None,
                "live_qualification": "open",
            }
        docs = self._live_fetch(window)
        next_cursor = str(start + len(window)) if start + len(window) < len(ids) else None
        return {
            "ok": True,
            "provider": "notion",
            "mode": "live",
            "documents": [d.to_dict() for d in docs],
            "cursor_before": str(start),
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
            "live_qualification": st.live_qualification,
        }

    def _fixture_docs(self, page_ids: list[str]) -> list[RemoteDocument]:
        by_id = {f["id"]: f for f in NOTION_FIXTURES}
        docs: list[RemoteDocument] = []
        for page_id in page_ids:
            row = by_id.get(page_id)
            if row is None:
                docs.append(
                    RemoteDocument(
                        id=page_id,
                        title=f"notion-fixture-missing:{page_id}",
                        text="",
                        uri=f"notion://fixture/{page_id}",
                        provider="notion",
                        revision="",
                        metadata={
                            "unreadable": True,
                            "reason": "unknown_fixture",
                            "mode": "fixtures",
                        },
                    )
                )
                continue
            text = str(row["text"])
            rev = _doc_revision(text, page_id=page_id)
            docs.append(
                RemoteDocument(
                    id=page_id,
                    title=str(row["title"]),
                    text=text,
                    uri=str(row["uri"]),
                    provider="notion",
                    revision=rev,
                    metadata={"mode": "fixtures", "revision": rev, "digest": rev},
                )
            )
        return docs

    def _live_fetch(self, page_ids: list[str]) -> list[RemoteDocument]:
        import httpx

        docs: list[RemoteDocument] = []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Notion-Version": self.version,
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=20.0) as client:
            for page_id in page_ids:
                page = client.get(
                    f"https://api.notion.com/v1/pages/{page_id}", headers=headers
                )
                if page.status_code >= 400:
                    docs.append(
                        RemoteDocument(
                            id=page_id,
                            title=f"notion:{page_id}",
                            text="",
                            uri=f"notion://page/{page_id}",
                            provider="notion",
                            metadata={
                                "unreadable": True,
                                "status_code": page.status_code,
                                "mode": "live",
                            },
                        )
                    )
                    continue
                title = _notion_title(page.json())
                text, block_cursor_meta = _notion_blocks_paginated(
                    client, page_id, headers, page_size=self.page_size
                )
                rev = _doc_revision(text, page_id=page_id)
                docs.append(
                    RemoteDocument(
                        id=page_id,
                        title=title or f"notion:{page_id}",
                        text=text,
                        uri=f"notion://page/{page_id}",
                        provider="notion",
                        revision=rev,
                        metadata={
                            "status_code": 200,
                            "mode": "live",
                            "revision": rev,
                            "blocks": block_cursor_meta,
                        },
                    )
                )
        return docs


class DriveReadAdapter:
    """Read-only Google Drive files when GOOGLE_DRIVE_TOKEN or GOOGLE_API_KEY is set."""

    def __init__(self) -> None:
        self.token = (os.environ.get("GOOGLE_DRIVE_TOKEN") or "").strip()
        self.api_key = (os.environ.get("GOOGLE_API_KEY") or "").strip()

    def status(self) -> RemoteAdapterStatus:
        if not self.token and not self.api_key:
            return RemoteAdapterStatus(
                provider="drive",
                available=False,
                auth_present=False,
                detail=(
                    "GOOGLE_DRIVE_TOKEN / GOOGLE_API_KEY absents — "
                    "Drive non qualifié (pas de protocole fixture) ; "
                    "étape live restante si besoin produit."
                ),
                scopes=["drive.files.readonly"],
                live_qualification="open",
                mode="unconfigured",
            )
        return RemoteAdapterStatus(
            provider="drive",
            available=True,
            auth_present=True,
            detail="Identifiants Drive détectés — lecture métadonnées/fichiers possible",
            scopes=["drive.files.readonly"],
            live_qualification="open",
            mode="live",
        )

    def fetch_files(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        file_ids: list[str] | None = None,
        start_cursor: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        if actor != profile_id:
            raise IsolationError("Drive ACL: actor must equal profile_id")
        st = self.status()
        if not st.available:
            raise PolicyDeniedError(st.detail)
        ids = file_ids or [
            p.strip()
            for p in (os.environ.get("GOOGLE_DRIVE_FILE_IDS") or "").split(",")
            if p.strip()
        ]
        try:
            start = max(0, int(start_cursor or "0"))
        except ValueError:
            start = 0
        soft = max(1, min(int(limit), 50))
        window = ids[start : start + soft]
        if not window:
            return {
                "ok": True,
                "provider": "drive",
                "mode": "live",
                "documents": [],
                "cursor_before": str(start),
                "next_cursor": None,
                "truncated": False,
                "live_qualification": st.live_qualification,
            }
        import httpx

        docs: list[RemoteDocument] = []
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with httpx.Client(timeout=20.0) as client:
            for file_id in window:
                params: dict[str, str] = {"fields": "id,name,mimeType,modifiedTime"}
                if self.api_key and not self.token:
                    params["key"] = self.api_key
                meta = client.get(
                    f"https://www.googleapis.com/drive/v3/files/{file_id}",
                    headers=headers,
                    params=params,
                )
                if meta.status_code >= 400:
                    docs.append(
                        RemoteDocument(
                            id=file_id,
                            title=f"drive:{file_id}",
                            text="",
                            uri=f"drive://file/{file_id}",
                            provider="drive",
                            metadata={
                                "unreadable": True,
                                "status_code": meta.status_code,
                                "mode": "live",
                            },
                        )
                    )
                    continue
                info = meta.json()
                export = client.get(
                    f"https://www.googleapis.com/drive/v3/files/{file_id}",
                    headers=headers,
                    params={
                        **({"key": self.api_key} if self.api_key and not self.token else {}),
                        "alt": "media",
                    },
                )
                text = ""
                if export.status_code < 400:
                    try:
                        text = export.content.decode("utf-8")
                    except UnicodeDecodeError:
                        text = ""
                rev = _doc_revision(text or str(info.get("modifiedTime") or ""), page_id=file_id)
                docs.append(
                    RemoteDocument(
                        id=file_id,
                        title=str(info.get("name") or file_id),
                        text=text,
                        uri=f"drive://file/{file_id}",
                        provider="drive",
                        revision=rev,
                        metadata={
                            "mimeType": info.get("mimeType"),
                            "modifiedTime": info.get("modifiedTime"),
                            "unreadable": not bool(text),
                            "mode": "live",
                            "revision": rev,
                        },
                    )
                )
        next_cursor = str(start + len(window)) if start + len(window) < len(ids) else None
        return {
            "ok": True,
            "provider": "drive",
            "mode": "live",
            "documents": [d.to_dict() for d in docs],
            "cursor_before": str(start),
            "next_cursor": next_cursor,
            "truncated": next_cursor is not None,
            "live_qualification": st.live_qualification,
        }


class RemoteConnectorHub:
    """Facade: statuses, sessions, paginated fetch, revoke → index cleanup hook."""

    def __init__(self, *, state_store: Any | None = None) -> None:
        self.state_store = state_store
        self._state_lock = state_lock()
        self.notion = NotionReadAdapter()
        self.drive = DriveReadAdapter()
        self._sessions: dict[UUID, RemoteSyncSession] = {}

    @staticmethod
    def _decode_session(row: dict) -> RemoteSyncSession:
        return RemoteSyncSession(
            id=UUID(row["id"]), profile_id=UUID(row["profile_id"]),
            project_id=UUID(row["project_id"]) if row.get("project_id") else None,
            provider=row["provider"], cursor=row["cursor"], status=row["status"],
            page_ids=list(row["page_ids"]), mode=row["mode"],
            created_at=datetime.fromisoformat(row["created_at"]),
            revoked_at=datetime.fromisoformat(row["revoked_at"]) if row.get("revoked_at") else None,
        )

    def _save(self, session: RemoteSyncSession) -> None:
        if self.state_store is not None:
            self.state_store.put(session.to_dict())
        else:
            self._sessions[session.id] = session

    def list_sessions(self, *, actor: UUID) -> list[RemoteSyncSession]:
        if self.state_store is not None:
            return [self._decode_session(row) for row in self.state_store.list(actor)]
        return [s for s in self._sessions.values() if s.profile_id == actor]

    def statuses(self) -> list[dict[str, Any]]:
        return [self.notion.status().to_dict(), self.drive.status().to_dict()]

    def preferred_available(self) -> str | None:
        # Prefer live Notion, then fixtures Notion (always available), then Drive live.
        n = self.notion.status()
        if n.auth_present:
            return "notion"
        d = self.drive.status()
        if d.available and d.auth_present:
            return "drive"
        if n.available:
            return "notion"
        return None

    def open_session(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        provider: str | None = None,
        project_id: UUID | None = None,
        page_ids: list[str] | None = None,
    ) -> RemoteSyncSession:
        if actor != profile_id:
            raise IsolationError("Remote session ACL")
        chosen = provider or self.preferred_available() or "notion"
        if chosen == "notion":
            mode = self.notion.status().mode
            ids = self.notion.list_page_ids(page_ids)
        elif chosen == "drive":
            st = self.drive.status()
            if not st.available:
                raise PolicyDeniedError(st.detail)
            mode = st.mode
            ids = page_ids or [
                p.strip()
                for p in (os.environ.get("GOOGLE_DRIVE_FILE_IDS") or "").split(",")
                if p.strip()
            ]
        else:
            raise PolicyDeniedError(f"Unknown remote provider '{chosen}'")
        session = RemoteSyncSession(
            id=uuid4(),
            profile_id=profile_id,
            provider=chosen,
            project_id=project_id,
            cursor="0",
            page_ids=ids,
            mode=mode,
        )
        self._save(session)
        return session

    @serialized_connector
    def sync_session(
        self,
        session_id: UUID,
        *,
        actor: UUID,
        limit: int = 10,
        consume=None,
    ) -> dict[str, Any]:
        session = replace(self._require_session(session_id, actor=actor))
        if session.status != "active":
            raise PolicyDeniedError("Remote sync session revoked")
        adapter = self.notion if session.provider == "notion" else self.drive
        if adapter.status().mode != session.mode:
            raise PolicyDeniedError("Remote connector mode changed; open a new session explicitly")
        if session.provider == "notion":
            result = self.notion.fetch_pages(
                actor=actor,
                profile_id=session.profile_id,
                page_ids=session.page_ids,
                start_cursor=session.cursor,
                limit=limit,
            )
        else:
            result = self.drive.fetch_files(
                actor=actor,
                profile_id=session.profile_id,
                file_ids=session.page_ids,
                start_cursor=session.cursor,
                limit=limit,
            )
        if not result.get("ok"):
            result["session"] = session.to_dict()
            return result
        start = int(session.cursor or "0")
        expected = min(max(1, min(int(limit), 50)), max(0, len(session.page_ids) - start))
        if len(result.get("documents") or []) != expected:
            result.update(ok=False, error="Incomplete remote batch; cursor unchanged", session=session.to_dict())
            return result
        if result.get("next_cursor") is not None:
            session.cursor = str(result["next_cursor"])
        else:
            # Exhausted — park at end for idempotent empty resume.
            try:
                session.cursor = str(int(session.cursor) + int(result.get("documents") and limit or 0))
            except ValueError:
                session.cursor = result.get("cursor_before") or session.cursor
            # Prefer explicit end marker from page count.
            try:
                start = int(result.get("cursor_before") or "0")
            except ValueError:
                start = 0
            session.cursor = str(start + len(result.get("documents") or []))
        with atomic_connector(self):
            if consume is not None:
                consume(session, result)
            self._save(session)
        result["session"] = session.to_dict()
        return result

    @serialized_connector
    def revoke_session(self, session_id: UUID, *, actor: UUID, consume=None) -> RemoteSyncSession:
        session = replace(self._require_session(session_id, actor=actor))
        session.status = "revoked"
        session.revoked_at = _utcnow()
        session.cursor = "0"
        with atomic_connector(self):
            if consume is not None:
                consume(session)
            self._save(session)
        return session

    def get_session(self, session_id: UUID, *, actor: UUID) -> RemoteSyncSession:
        return self._require_session(session_id, actor=actor)

    def fetch(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        provider: str | None = None,
        page_ids: list[str] | None = None,
        start_cursor: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        chosen = provider or self.preferred_available()
        if chosen is None:
            return {
                "ok": False,
                "provider": None,
                "documents": [],
                "status": {
                    "detail": "Aucun adaptateur distant — chemin local utilisable seul.",
                    "adapters": self.statuses(),
                    "live_qualification": "open",
                },
            }
        if chosen == "notion":
            result = self.notion.fetch_pages(
                actor=actor,
                profile_id=profile_id,
                page_ids=page_ids,
                start_cursor=start_cursor,
                limit=limit,
            )
        elif chosen == "drive":
            try:
                result = self.drive.fetch_files(
                    actor=actor,
                    profile_id=profile_id,
                    file_ids=page_ids,
                    start_cursor=start_cursor,
                    limit=limit,
                )
            except PolicyDeniedError as exc:
                return {
                    "ok": False,
                    "provider": "drive",
                    "documents": [],
                    "status": {
                        "detail": str(exc),
                        "adapters": self.statuses(),
                        "live_qualification": "open",
                    },
                }
        else:
            raise PolicyDeniedError(f"Unknown remote provider '{chosen}'")
        result["status"] = {"adapters": self.statuses()}
        return result

    def _require_session(self, session_id: UUID, *, actor: UUID) -> RemoteSyncSession:
        if self.state_store is not None:
            row = self.state_store.get(session_id)
            session = self._decode_session(row) if row is not None else None
        else:
            session = self._sessions.get(session_id)
        if session is None:
            raise NotFoundError(f"Unknown remote session {session_id}")
        if session.profile_id != actor:
            raise IsolationError("Cross-profile remote session denied")
        return session


def _notion_title(page: dict[str, Any]) -> str:
    props = page.get("properties") or {}
    for value in props.values():
        if not isinstance(value, dict):
            continue
        if value.get("type") == "title":
            parts = value.get("title") or []
            return "".join(str(p.get("plain_text") or "") for p in parts)
    return str(page.get("id") or "")


def _notion_blocks_text(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    for block in payload.get("results") or []:
        btype = block.get("type")
        body = block.get(btype) or {}
        rich = body.get("rich_text") or []
        line = "".join(str(r.get("plain_text") or "") for r in rich)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _notion_blocks_paginated(
    client: Any,
    page_id: str,
    headers: dict[str, str],
    *,
    page_size: int = 50,
    max_pages: int = 20,
) -> tuple[str, dict[str, Any]]:
    """Fetch block children with Notion start_cursor pagination."""
    lines: list[str] = []
    cursor: str | None = None
    pages = 0
    truncated = False
    while pages < max_pages:
        params: dict[str, Any] = {"page_size": page_size}
        if cursor:
            params["start_cursor"] = cursor
        resp = client.get(
            f"https://api.notion.com/v1/blocks/{page_id}/children",
            headers=headers,
            params=params,
        )
        pages += 1
        if resp.status_code >= 400:
            break
        payload = resp.json()
        chunk = _notion_blocks_text(payload)
        if chunk:
            lines.append(chunk)
        if not payload.get("has_more"):
            cursor = None
            break
        cursor = payload.get("next_cursor")
        if not cursor:
            break
    else:
        truncated = True
    return "\n".join(lines), {
        "block_pages": pages,
        "next_cursor": cursor,
        "truncated": truncated,
    }


def new_remote_sync_id() -> UUID:
    return uuid4()
