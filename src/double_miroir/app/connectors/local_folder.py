"""Dossier local serveur — racine autorisée, RO, identité, révision, curseur (étape 11.1).

Le navigateur importe les fichiers du poste (upload HTTP). Ce connecteur ne voit
que le FS de la machine serveur sous les racines autorisées — jamais le disque
d'un utilisateur distant.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field, asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.connectors.runtime_state import serialized_connector, state_lock, atomic_connector
from double_miroir.domain.entities import Connector, ConnectorKind, ConnectorStatus
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _file_identity(*, binding_id: UUID, rel_path: str) -> str:
    """Stable identity for a file under a binding (independent of abs path)."""
    return f"local:{binding_id}:{rel_path}"


def _content_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _revision(*, mtime_ns: int, digest: str, size: int) -> str:
    return f"{mtime_ns}:{size}:{digest[:16]}"


@dataclass
class LocalFolderConfig:
    root: str
    read_only: bool = True
    max_files: int = 200
    max_file_bytes: int = 2_000_000
    scan_batch_size: int = 48
    origin_machine: str = "server"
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
    sync_cursor: str = "0"
    last_sync_at: datetime | None = None
    created_at: datetime = field(default_factory=_utcnow)
    revoked_at: datetime | None = None
    revisions: dict[str, str] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "profile_id": str(self.profile_id),
            "project_id": str(self.project_id) if self.project_id else None,
            "connector_id": str(self.connector_id) if self.connector_id else None,
            "root": self.config.root,
            "read_only": self.config.read_only,
            "max_files": self.config.max_files,
            "scan_batch_size": self.config.scan_batch_size,
            "origin_machine": self.config.origin_machine,
            "sync_cursor": self.sync_cursor,
            "last_sync_at": self.last_sync_at.isoformat() if self.last_sync_at else None,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
            "sees_remote_user_fs": False,
        }


@dataclass
class LocalSyncReceipt:
    binding_id: UUID
    cursor_before: str
    cursor_after: str
    scanned: int
    returned: int
    truncated: bool
    items: list[dict[str, Any]]
    revoked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "binding_id": str(self.binding_id),
            "cursor_before": self.cursor_before,
            "cursor_after": self.cursor_after,
            "scanned": self.scanned,
            "returned": self.returned,
            "truncated": self.truncated,
            "items": self.items,
            "revoked": self.revoked,
        }


class LocalFolderConnector:
    """Filesystem connector constrained to an authorized absolute root on the server."""

    def __init__(self, *, allowed_roots: list[str] | None = None, state_store: Any | None = None, data_root: Path | None = None) -> None:
        # Default allowlist: workspace data dir + explicit DM_LOCAL_FOLDER_ROOTS.
        defaults = [str(((data_root or Path(os.environ.get("DM_DATA_ROOT") or ".dm-data")) / "local-folders").resolve())]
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
        self.state_store = state_store
        self._state_lock = state_lock()

    @staticmethod
    def _decode_binding(row: dict) -> LocalFolderBinding:
        config = dict(row["config"])
        config["extensions"] = tuple(config["extensions"])
        return LocalFolderBinding(
            id=UUID(row["id"]), profile_id=UUID(row["profile_id"]),
            project_id=UUID(row["project_id"]) if row.get("project_id") else None,
            config=LocalFolderConfig(**config), status=row["status"],
            connector_id=UUID(row["connector_id"]) if row.get("connector_id") else None,
            sync_cursor=row["sync_cursor"],
            last_sync_at=datetime.fromisoformat(row["last_sync_at"]) if row.get("last_sync_at") else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            revoked_at=datetime.fromisoformat(row["revoked_at"]) if row.get("revoked_at") else None,
            revisions=dict(row.get("revisions", {})),
        )

    def _save(self, binding: LocalFolderBinding) -> None:
        if self.state_store is not None:
            payload = {**binding.to_dict(), "config": asdict(binding.config),
                       "revisions": binding.revisions}
            self.state_store.put(payload)
        else:
            self._bindings[binding.id] = binding

    def connect(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        root: str,
        project_id: UUID | None = None,
        read_only: bool = True,
        max_files: int = 200,
        scan_batch_size: int = 48,
        origin_machine: str = "server",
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
            scan_batch_size=max(1, min(int(scan_batch_size), 200)),
            origin_machine=(origin_machine or "server")[:64],
        )
        binding = LocalFolderBinding(
            id=uuid4(),
            profile_id=profile_id,
            project_id=project_id,
            config=cfg,
            status="connected",
            connector_id=uuid4(),
            sync_cursor="0",
        )
        self._save(binding)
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
            sync_cursor=binding.sync_cursor or "0",
            source_acl={
                "profile_id": str(binding.profile_id),
                "project_id": str(binding.project_id) if binding.project_id else None,
                "root": binding.config.root,
                "read_only": binding.config.read_only,
                "origin_machine": binding.config.origin_machine,
                "sees_remote_user_fs": False,
            },
        )
        # Fresh bindings already have a stable connector ID persisted at creation.
        if binding.connector_id is None:
            binding.connector_id = connector.id
            self._save(binding)
        return connector

    def list_for_profile(self, *, actor: UUID, profile_id: UUID) -> list[LocalFolderBinding]:
        if actor != profile_id:
            raise IsolationError("Local folder list ACL")
        if self.state_store is not None:
            return [self._decode_binding(row) for row in self.state_store.list(profile_id)]
        return [b for b in self._bindings.values() if b.profile_id == profile_id]

    def get(self, binding_id: UUID, *, actor: UUID) -> LocalFolderBinding:
        if self.state_store is not None:
            row = self.state_store.get(binding_id)
            binding = self._decode_binding(row) if row is not None else None
        else:
            binding = self._bindings.get(binding_id)
        if binding is None:
            raise NotFoundError(f"Unknown local folder {binding_id}")
        if binding.profile_id != actor:
            raise IsolationError("Cross-profile local folder access denied")
        return binding

    @serialized_connector
    def revoke(self, binding_id: UUID, *, actor: UUID, consume=None) -> LocalFolderBinding:
        binding = replace(self.get(binding_id, actor=actor))
        binding.status = "revoked"
        binding.revoked_at = _utcnow()
        binding.sync_cursor = "0"
        binding.revisions = {}
        with atomic_connector(self):
            if consume is not None:
                consume(binding)
            self._save(binding)
        return binding

    def list_files(
        self, binding_id: UUID, *, actor: UUID
    ) -> list[dict[str, Any]]:
        binding = self.get(binding_id, actor=actor)
        if binding.status != "connected":
            raise PolicyDeniedError("Local folder revoked")
        root = self._authorize_root(binding.config.root, create=False)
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
            rel = str(path.relative_to(root))
            st = path.stat()
            identity = _file_identity(binding_id=binding.id, rel_path=rel)
            files.append(
                {
                    "path": rel,
                    "abs_path": str(path),
                    "file_id": identity,
                    "byte_size": st.st_size,
                    "mtime_ns": getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)),
                    "readable": st.st_size <= binding.config.max_file_bytes,
                }
            )
            if len(files) >= binding.config.max_files:
                break
        return files

    @serialized_connector
    def sync_bounded(
        self,
        binding_id: UUID,
        *,
        actor: UUID,
        cursor: str | None = None,
        limit: int | None = None,
        consume=None,
    ) -> LocalSyncReceipt:
        """Bounded, resumable scan with stable file identity + content revision."""
        binding = self.get(binding_id, actor=actor)
        if binding.status != "connected":
            raise PolicyDeniedError("Local folder revoked")
        cursor_before = cursor if cursor is not None else (binding.sync_cursor or "0")
        try:
            start = max(0, int(cursor_before))
        except ValueError:
            start = 0
        batch = limit if limit is not None else binding.config.scan_batch_size
        batch = max(1, min(int(batch), binding.config.max_files))

        metas = self.list_files(binding_id, actor=actor)
        window = metas[start : start + batch]
        items: list[dict[str, Any]] = []
        root = self._authorize_root(binding.config.root, create=False)
        revisions = dict(binding.revisions)
        for meta in window:
            path = root / meta["path"]
            identity = meta["file_id"]
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise OSError("file outside authorized root or symbolic link")
                if meta["readable"]:
                    with path.open("rb") as stream:
                        raw = stream.read(binding.config.max_file_bytes + 1)
                    if len(raw) > binding.config.max_file_bytes:
                        raise OSError("file exceeds configured byte limit")
                else:
                    raw = b""
            except OSError as exc:
                items.append(
                    {
                        "path": meta["path"],
                        "title": meta["path"],
                        "text": "",
                        "source_id": identity,
                        "file_id": identity,
                        "revision": "",
                        "metadata": {
                            "unreadable": True,
                            "reason": str(exc),
                            "byte_size": meta["byte_size"],
                            "origin_machine": binding.config.origin_machine,
                        },
                    }
                )
                continue
            if not meta["readable"]:
                items.append(
                    {
                        "path": meta["path"],
                        "title": meta["path"],
                        "text": "",
                        "source_id": identity,
                        "file_id": identity,
                        "revision": "",
                        "metadata": {
                            "unreadable": True,
                            "reason": "too_large",
                            "byte_size": meta["byte_size"],
                            "origin_machine": binding.config.origin_machine,
                        },
                    }
                )
                continue
            digest = _content_digest(raw)
            revision = _revision(
                mtime_ns=int(meta["mtime_ns"]),
                digest=digest,
                size=len(raw),
            )
            prev = revisions.get(identity)
            changed = prev != revision
            revisions[identity] = revision
            text, unreadable_meta = self._decode_text(raw, path)
            item_meta: dict[str, Any] = {
                "byte_size": len(raw),
                "read_only": binding.config.read_only,
                "root": binding.config.root,
                "origin_machine": binding.config.origin_machine,
                "digest": digest,
                "revision": revision,
                "changed": changed or prev is None,
                "sees_remote_user_fs": False,
            }
            if unreadable_meta:
                item_meta.update(unreadable_meta)
            items.append(
                {
                    "path": meta["path"],
                    "title": meta["path"],
                    "text": text,
                    "source_id": identity,
                    "file_id": identity,
                    "revision": revision,
                    "metadata": item_meta,
                }
            )

        cursor_after = str(start + len(window))
        truncated = start + len(window) < len(metas)
        receipt = LocalSyncReceipt(
            binding_id=binding_id,
            cursor_before=str(start),
            cursor_after=cursor_after,
            scanned=len(metas),
            returned=len(items),
            truncated=truncated,
            items=items,
        )
        with atomic_connector(self):
            if consume is not None:
                consume(binding, receipt)
            binding.sync_cursor = cursor_after
            binding.last_sync_at = _utcnow()
            binding.revisions = revisions
            self._save(binding)
        return receipt

    def read_files(
        self, binding_id: UUID, *, actor: UUID
    ) -> list[dict[str, Any]]:
        """Full read under max_files (compat). Prefer sync_bounded for resume."""
        receipt = self.sync_bounded(
            binding_id,
            actor=actor,
            cursor="0",
            limit=self.get(binding_id, actor=actor).config.max_files,
        )
        return receipt.items

    def status(self) -> dict[str, Any]:
        return {
            "kind": "local-folder",
            "available": True,
            "allowed_roots": list(self.allowed_roots),
            "default_read_only": True,
            "bindings": len(self.state_store.list()) if self.state_store is not None else len(self._bindings),
            "origin": "server",
            "sees_remote_user_fs": False,
            "browser_import": "poste",
            "detail": (
                "Racines serveur autorisées uniquement. "
                "Le navigateur importe les fichiers du poste via upload ; "
                "une installation distante ne voit pas le FS utilisateur distant."
            ),
        }

    def _authorize_root(self, root: str, *, create: bool = True) -> Path:
        candidate = Path(root).expanduser().resolve()
        for allowed in self.allowed_roots:
            allowed_path = Path(allowed)  # canonical path captured at construction
            try:
                candidate.relative_to(allowed_path)
                if create:
                    candidate.mkdir(parents=True, exist_ok=True)
                elif not candidate.is_dir():
                    raise PolicyDeniedError("Authorized folder is no longer available")
                return candidate
            except ValueError:
                continue
        raise PolicyDeniedError(
            f"Root '{candidate}' is outside authorized roots: {self.allowed_roots}"
        )

    def _decode_text(self, raw: bytes, path: Path) -> tuple[str, dict[str, Any] | None]:
        try:
            return raw.decode("utf-8"), None
        except UnicodeDecodeError:
            if path.suffix.lower() == ".pdf":
                return self._pdf_text_or_stub(raw, str(path)), None
            return "", {
                "unreadable": True,
                "reason": "binary",
                "byte_size": len(raw),
            }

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
