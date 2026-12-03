"""Real local-folder connector — authorized root, read-only by default (Lot 3)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from double_miroir.domain.entities import Connector, ConnectorKind, ConnectorStatus
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class LocalFolderConfig:
    root: str
    read_only: bool = True
    max_files: int = 200
    max_file_bytes: int = 2_000_000
    extensions: tuple[str, ...] = (
        ".txt",
        ".md",
        ".csv",
        ".tsv",
        ".json",
        ".html",
        ".pdf",
        ".py",
        ".log",
    )


@dataclass
class LocalFolderBinding:
    id: UUID
    profile_id: UUID
    project_id: UUID | None
    config: LocalFolderConfig
    status: str = "connected"
    connector_id: UUID | None = None
    created_at: datetime = field(default_factory=_utcnow)
    revoked_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "profile_id": str(self.profile_id),
            "project_id": str(self.project_id) if self.project_id else None,
            "connector_id": str(self.connector_id) if self.connector_id else None,
            "root": self.config.root,
            "read_only": self.config.read_only,
            "max_files": self.config.max_files,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


class LocalFolderConnector:
    """Filesystem connector constrained to an authorized absolute root."""

    def __init__(self, *, allowed_roots: list[str] | None = None) -> None:
        # Default allowlist: workspace data dir + explicit DM_LOCAL_FOLDER_ROOTS.
        defaults = [str((Path(".dm-data") / "local-folders").resolve())]
        env_roots = [
            p.strip()
            for p in (os.environ.get("DM_LOCAL_FOLDER_ROOTS") or "").split(os.pathsep)
            if p.strip()
        ]
        roots = allowed_roots if allowed_roots is not None else (defaults + env_roots)
        self.allowed_roots = [str(Path(r).expanduser().resolve()) for r in roots]
        for root in self.allowed_roots:
            Path(root).mkdir(parents=True, exist_ok=True)
        self._bindings: dict[UUID, LocalFolderBinding] = {}

    def connect(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        root: str,
        project_id: UUID | None = None,
        read_only: bool = True,
        max_files: int = 200,
    ) -> LocalFolderBinding:
        if actor != profile_id:
            raise IsolationError("Local folder ACL: actor must equal profile_id")
        resolved = self._authorize_root(root)
        # Read-only is the default product posture; writes refused even if flag flipped
        # unless explicitly allowed by env (still never escapes authorized root).
        allow_write = (
            not read_only and os.environ.get("DM_LOCAL_FOLDER_WRITE") == "1"
        )
        cfg = LocalFolderConfig(
            root=str(resolved),
            read_only=not allow_write,
            max_files=max(1, min(int(max_files), 500)),
        )
        binding = LocalFolderBinding(
            id=uuid4(),
            profile_id=profile_id,
            project_id=project_id,
            config=cfg,
            status="connected",
        )
        self._bindings[binding.id] = binding
        return binding

    def attach_connector_entity(self, binding: LocalFolderBinding) -> Connector:
        """Materialize a Connector entity for the shared connectors table/UI."""
        connector = Connector(
            id=binding.connector_id or uuid4(),
            profile_id=binding.profile_id,
            project_id=binding.project_id,
            kind=ConnectorKind.OTHER,
            provider_name="local-folder",
            scopes=["filesystem.readonly"] if binding.config.read_only else ["filesystem.read"],
            status=ConnectorStatus.CONNECTED,
            oauth_handle="",
            sync_cursor="0",
            source_acl={
                "profile_id": str(binding.profile_id),
                "project_id": str(binding.project_id) if binding.project_id else None,
                "root": binding.config.root,
                "read_only": binding.config.read_only,
            },
        )
        binding.connector_id = connector.id
        self._bindings[binding.id] = binding
        return connector

    def list_for_profile(self, *, actor: UUID, profile_id: UUID) -> list[LocalFolderBinding]:
        if actor != profile_id:
            raise IsolationError("Local folder list ACL")
        return [b for b in self._bindings.values() if b.profile_id == profile_id]

    def get(self, binding_id: UUID, *, actor: UUID) -> LocalFolderBinding:
        try:
            binding = self._bindings[binding_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown local folder {binding_id}") from exc
        if binding.profile_id != actor:
            raise IsolationError("Cross-profile local folder access denied")
        return binding

    def revoke(self, binding_id: UUID, *, actor: UUID) -> LocalFolderBinding:
        binding = self.get(binding_id, actor=actor)
        binding.status = "revoked"
        binding.revoked_at = _utcnow()
        self._bindings[binding_id] = binding
        return binding

    def list_files(
        self, binding_id: UUID, *, actor: UUID
    ) -> list[dict[str, Any]]:
        binding = self.get(binding_id, actor=actor)
        if binding.status != "connected":
            raise PolicyDeniedError("Local folder revoked")
        root = Path(binding.config.root)
        files: list[dict[str, Any]] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in binding.config.extensions:
                continue
            try:
                path.resolve().relative_to(root.resolve())
            except ValueError:
                continue
            st = path.stat()
            files.append(
                {
                    "path": str(path.relative_to(root)),
                    "abs_path": str(path),
                    "byte_size": st.st_size,
                    "readable": st.st_size <= binding.config.max_file_bytes,
                }
            )
            if len(files) >= binding.config.max_files:
                break
        return files

    def read_files(
        self, binding_id: UUID, *, actor: UUID
    ) -> list[dict[str, Any]]:
        """Read-only extract of text-ish files under the authorized root."""
        binding = self.get(binding_id, actor=actor)
        if binding.status != "connected":
            raise PolicyDeniedError("Local folder revoked")
        if not binding.config.read_only and os.environ.get("DM_LOCAL_FOLDER_WRITE") != "1":
            # Defensive: even misconfigured bindings stay read-bound for sync.
            pass
        root = Path(binding.config.root)
        items: list[dict[str, Any]] = []
        for meta in self.list_files(binding_id, actor=actor):
            path = root / meta["path"]
            if not meta["readable"]:
                items.append(
                    {
                        "path": meta["path"],
                        "title": meta["path"],
                        "text": "",
                        "source_id": f"local:{binding.id}:{meta['path']}",
                        "metadata": {
                            "unreadable": True,
                            "reason": "too_large",
                            "byte_size": meta["byte_size"],
                        },
                    }
                )
                continue
            try:
                raw = path.read_bytes()
            except OSError as exc:
                items.append(
                    {
                        "path": meta["path"],
                        "title": meta["path"],
                        "text": "",
                        "source_id": f"local:{binding.id}:{meta['path']}",
                        "metadata": {"unreadable": True, "reason": str(exc)},
                    }
                )
                continue
            # Binary PDF: keep a structural stub when not UTF-8 text.
            text: str
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                if path.suffix.lower() == ".pdf":
                    text = self._pdf_text_or_stub(raw, meta["path"])
                else:
                    items.append(
                        {
                            "path": meta["path"],
                            "title": meta["path"],
                            "text": "",
                            "source_id": f"local:{binding.id}:{meta['path']}",
                            "metadata": {
                                "unreadable": True,
                                "reason": "binary",
                                "byte_size": len(raw),
                            },
                        }
                    )
                    continue
            items.append(
                {
                    "path": meta["path"],
                    "title": meta["path"],
                    "text": text,
                    "source_id": f"local:{binding.id}:{meta['path']}",
                    "metadata": {
                        "byte_size": len(raw),
                        "read_only": binding.config.read_only,
                        "root": binding.config.root,
                    },
                }
            )
        return items

    def status(self) -> dict[str, Any]:
        return {
            "kind": "local-folder",
            "available": True,
            "allowed_roots": list(self.allowed_roots),
            "default_read_only": True,
            "bindings": len(self._bindings),
        }

    def _authorize_root(self, root: str) -> Path:
        candidate = Path(root).expanduser().resolve()
        for allowed in self.allowed_roots:
            allowed_path = Path(allowed).resolve()
            try:
                candidate.relative_to(allowed_path)
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate
            except ValueError:
                continue
        raise PolicyDeniedError(
            f"Root '{candidate}' is outside authorized roots: {self.allowed_roots}"
        )

    def _pdf_text_or_stub(self, raw: bytes, path: str) -> str:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(__import__("io").BytesIO(raw))
            parts = []
            for i, page in enumerate(reader.pages[:20]):
                parts.append(page.extract_text() or "")
            text = "\n".join(parts).strip()
            if text:
                return text
        except Exception:
            pass
        return f"[PDF stub — no text layer] path={path} bytes={len(raw)}"
