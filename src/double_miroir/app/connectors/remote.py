"""Remote read adapters (Notion / Drive) — live if auth present, else clear status."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.domain.errors import IsolationError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RemoteAdapterStatus:
    provider: str
    available: bool
    auth_present: bool
    detail: str
    scopes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "available": self.available,
            "auth_present": self.auth_present,
            "detail": self.detail,
            "scopes": self.scopes,
        }


@dataclass
class RemoteDocument:
    id: str
    title: str
    text: str
    uri: str
    provider: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "text": self.text,
            "uri": self.uri,
            "provider": self.provider,
            "metadata": self.metadata,
        }


class NotionReadAdapter:
    """Read-only Notion pages when NOTION_API_KEY (+ optional page ids) is set."""

    def __init__(self) -> None:
        self.api_key = (os.environ.get("NOTION_API_KEY") or "").strip()
        self.version = os.environ.get("NOTION_VERSION") or "2022-06-28"

    def status(self) -> RemoteAdapterStatus:
        if not self.api_key:
            return RemoteAdapterStatus(
                provider="notion",
                available=False,
                auth_present=False,
                detail="NOTION_API_KEY absent — connecteur distant indisponible ; "
                "utilisez le dossier local.",
                scopes=["notion.pages.readonly"],
            )
        return RemoteAdapterStatus(
            provider="notion",
            available=True,
            auth_present=True,
            detail="NOTION_API_KEY détectée — lecture pages possible",
            scopes=["notion.pages.readonly"],
        )

    def fetch_pages(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        page_ids: list[str] | None = None,
    ) -> list[RemoteDocument]:
        if actor != profile_id:
            raise IsolationError("Notion ACL: actor must equal profile_id")
        st = self.status()
        if not st.available:
            raise PolicyDeniedError(st.detail)
        ids = page_ids or [
            p.strip()
            for p in (os.environ.get("NOTION_PAGE_IDS") or "").split(",")
            if p.strip()
        ]
        if not ids:
            return []
        import httpx

        docs: list[RemoteDocument] = []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Notion-Version": self.version,
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=20.0) as client:
            for page_id in ids[:20]:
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
                            },
                        )
                    )
                    continue
                title = _notion_title(page.json())
                blocks = client.get(
                    f"https://api.notion.com/v1/blocks/{page_id}/children",
                    headers=headers,
                )
                text = (
                    _notion_blocks_text(blocks.json())
                    if blocks.status_code < 400
                    else ""
                )
                docs.append(
                    RemoteDocument(
                        id=page_id,
                        title=title or f"notion:{page_id}",
                        text=text,
                        uri=f"notion://page/{page_id}",
                        provider="notion",
                        metadata={"status_code": 200},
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
                detail="GOOGLE_DRIVE_TOKEN / GOOGLE_API_KEY absents — "
                "Drive distant indisponible ; dossier local utilisable seul.",
                scopes=["drive.files.readonly"],
            )
        return RemoteAdapterStatus(
            provider="drive",
            available=True,
            auth_present=True,
            detail="Identifiants Drive détectés — lecture métadonnées/fichiers possible",
            scopes=["drive.files.readonly"],
        )

    def fetch_files(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        file_ids: list[str] | None = None,
    ) -> list[RemoteDocument]:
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
        if not ids:
            return []
        import httpx

        docs: list[RemoteDocument] = []
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with httpx.Client(timeout=20.0) as client:
            for file_id in ids[:20]:
                params: dict[str, str] = {"fields": "id,name,mimeType"}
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
                docs.append(
                    RemoteDocument(
                        id=file_id,
                        title=str(info.get("name") or file_id),
                        text=text,
                        uri=f"drive://file/{file_id}",
                        provider="drive",
                        metadata={
                            "mimeType": info.get("mimeType"),
                            "unreadable": not bool(text),
                        },
                    )
                )
        return docs


class RemoteConnectorHub:
    """Facade: report statuses + fetch when auth exists."""

    def __init__(self) -> None:
        self.notion = NotionReadAdapter()
        self.drive = DriveReadAdapter()

    def statuses(self) -> list[dict[str, Any]]:
        return [self.notion.status().to_dict(), self.drive.status().to_dict()]

    def preferred_available(self) -> str | None:
        if self.notion.status().available:
            return "notion"
        if self.drive.status().available:
            return "drive"
        return None

    def fetch(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        provider: str | None = None,
    ) -> dict[str, Any]:
        chosen = provider or self.preferred_available()
        if chosen is None:
            return {
                "ok": False,
                "provider": None,
                "documents": [],
                "status": {
                    "detail": "Aucun adaptateur distant authentifié — "
                    "chemin local utilisable seul.",
                    "adapters": self.statuses(),
                },
            }
        if chosen == "notion":
            docs = self.notion.fetch_pages(actor=actor, profile_id=profile_id)
        elif chosen == "drive":
            docs = self.drive.fetch_files(actor=actor, profile_id=profile_id)
        else:
            raise PolicyDeniedError(f"Unknown remote provider '{chosen}'")
        return {
            "ok": True,
            "provider": chosen,
            "documents": [d.to_dict() for d in docs],
            "status": {"adapters": self.statuses()},
        }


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


def new_remote_sync_id() -> UUID:
    return uuid4()
