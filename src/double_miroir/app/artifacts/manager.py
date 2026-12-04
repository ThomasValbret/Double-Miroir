"""Artifact + ArtifactVersion manager with durable object-store content refs."""

from __future__ import annotations

import difflib
import hashlib
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from double_miroir.adapters.persistence.artifact_store import (
    ArtifactStore,
    InMemoryArtifactStore,
)
from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.domain.entities import Artifact, ArtifactKind, ArtifactVersion
from double_miroir.domain.errors import IsolationError, NotFoundError, VersionConflictError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _blob_key_from_ref(content_ref: str) -> str:
    for prefix in ("stub://", "file://"):
        if content_ref.startswith(prefix):
            return content_ref[len(prefix) :]
    return content_ref


class ArtifactManager:
    """Canvas / documents versioned separately from the chat thread."""

    def __init__(
        self,
        store: ObjectStoreStub | Any | None = None,
        *,
        artifact_store: ArtifactStore | None = None,
    ) -> None:
        self.store = store or ObjectStoreStub()
        self.artifact_store: ArtifactStore = artifact_store or InMemoryArtifactStore()
        # Process-local mirrors for fast path / tests without store reload.
        self._artifacts: dict[UUID, Artifact] = {}
        self._versions: dict[UUID, list[ArtifactVersion]] = {}

    def create(
        self,
        *,
        profile_id: UUID,
        title: str,
        content: str | bytes,
        kind: ArtifactKind = ArtifactKind.CANVAS,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        summary: str = "",
        language: str = "",
        created_by_run_id: UUID | None = None,
    ) -> tuple[Artifact, ArtifactVersion]:
        artifact = Artifact(
            profile_id=profile_id,
            project_id=project_id,
            conversation_id=conversation_id,
            kind=kind,
            title=title,
            language=language,
            latest_version=0,
        )
        self._artifacts[artifact.id] = artifact
        self._versions[artifact.id] = []
        self.artifact_store.upsert_artifact(artifact)
        version = self.add_version(
            artifact_id=artifact.id,
            actor=profile_id,
            content=content,
            summary=summary or f"Initial {kind.value}",
            created_by_run_id=created_by_run_id,
        )
        return artifact, version

    def add_version(
        self,
        *,
        artifact_id: UUID,
        actor: UUID,
        content: str | bytes,
        summary: str = "",
        created_by_run_id: UUID | None = None,
        base_version: int | None = None,
        expected_content_hash: str | None = None,
    ) -> ArtifactVersion:
        artifact = self._require(artifact_id, actor)
        if base_version is not None or expected_content_hash:
            latest = self.latest(artifact_id, actor=actor)
            if base_version is not None and int(base_version) != int(latest.version):
                raise VersionConflictError(
                    f"canvas version conflict: base={base_version} latest={latest.version}"
                )
            if (
                expected_content_hash
                and str(expected_content_hash) != str(latest.content_hash)
            ):
                raise VersionConflictError(
                    "canvas content_hash conflict against latest version"
                )
        data = content.encode("utf-8") if isinstance(content, str) else content
        digest = hashlib.sha256(data).hexdigest()
        next_version = artifact.latest_version + 1
        key = f"artifacts/{artifact_id}/v{next_version}-{digest[:12]}"
        content_ref = self.store.put(key, data)
        version = ArtifactVersion(
            artifact_id=artifact_id,
            version=next_version,
            content_ref=content_ref,
            content_hash=digest,
            summary=summary,
            created_by_run_id=created_by_run_id,
        )
        self._versions.setdefault(artifact_id, []).append(version)
        self.artifact_store.upsert_version(version)
        artifact.latest_version = next_version
        artifact.updated_at = _utcnow()
        self._artifacts[artifact_id] = artifact
        self.artifact_store.upsert_artifact(artifact)
        return version

    def get(self, artifact_id: UUID, *, actor: UUID) -> Artifact:
        return self._require(artifact_id, actor)

    def get_version(
        self,
        artifact_id: UUID,
        version: int,
        *,
        actor: UUID,
    ) -> ArtifactVersion:
        self._require(artifact_id, actor)
        for item in self._versions.get(artifact_id, []) or self.artifact_store.list_versions(
            artifact_id
        ):
            if item.version == version:
                return item
        raise NotFoundError(f"Unknown version {version} of artifact {artifact_id}")

    def latest(self, artifact_id: UUID, *, actor: UUID) -> ArtifactVersion:
        artifact = self._require(artifact_id, actor)
        return self.get_version(artifact_id, artifact.latest_version, actor=actor)

    def read_content(
        self,
        artifact_id: UUID,
        *,
        actor: UUID,
        version: int | None = None,
    ) -> bytes:
        if version is None:
            ver = self.latest(artifact_id, actor=actor)
        else:
            ver = self.get_version(artifact_id, version, actor=actor)
        key = _blob_key_from_ref(ver.content_ref)
        return self.store.get(key)

    def list_for_profile(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        kind: ArtifactKind | None = None,
    ) -> list[Artifact]:
        # Prefer durable store listing when available (covers restart).
        stored = self.artifact_store.list_artifacts(
            profile_id,
            project_id=project_id,
            conversation_id=conversation_id,
            kind=kind,
        )
        if stored:
            for art in stored:
                self._artifacts[art.id] = art
                if art.id not in self._versions:
                    self._versions[art.id] = self.artifact_store.list_versions(art.id)
            return stored
        out = [a for a in self._artifacts.values() if a.profile_id == profile_id]
        if project_id is not None:
            out = [a for a in out if a.project_id == project_id]
        if conversation_id is not None:
            out = [a for a in out if a.conversation_id == conversation_id]
        if kind is not None:
            out = [a for a in out if a.kind is kind]
        return sorted(out, key=lambda a: a.updated_at, reverse=True)

    def list_versions(self, artifact_id: UUID, *, actor: UUID) -> list[ArtifactVersion]:
        self._require(artifact_id, actor)
        rows = list(self._versions.get(artifact_id) or [])
        if not rows:
            rows = self.artifact_store.list_versions(artifact_id)
            self._versions[artifact_id] = rows
        return rows

    def diff(
        self,
        artifact_id: UUID,
        *,
        actor: UUID,
        from_version: int,
        to_version: int | None = None,
    ) -> dict:
        """Unified text diff between two versions (content stays out of messages)."""
        left = self.read_content(artifact_id, actor=actor, version=from_version).decode(
            "utf-8", errors="replace"
        )
        if to_version is None:
            to_version = self._require(artifact_id, actor).latest_version
        right = self.read_content(artifact_id, actor=actor, version=to_version).decode(
            "utf-8", errors="replace"
        )
        lines = list(
            difflib.unified_diff(
                left.splitlines(keepends=True),
                right.splitlines(keepends=True),
                fromfile=f"v{from_version}",
                tofile=f"v{to_version}",
            )
        )
        return {
            "artifact_id": str(artifact_id),
            "from_version": from_version,
            "to_version": to_version,
            "unified": "".join(lines),
            "changed": left != right,
        }

    def restore(
        self,
        artifact_id: UUID,
        *,
        actor: UUID,
        version: int,
        created_by_run_id: UUID | None = None,
    ) -> ArtifactVersion:
        """Create a new head version from an older one (does not rewrite history)."""
        content = self.read_content(artifact_id, actor=actor, version=version)
        return self.add_version(
            artifact_id=artifact_id,
            actor=actor,
            content=content,
            summary=f"Restored from v{version}",
            created_by_run_id=created_by_run_id,
        )

    def update_meta(
        self,
        artifact_id: UUID,
        *,
        actor: UUID,
        title: str | None = None,
        language: str | None = None,
    ) -> Artifact:
        artifact = self._require(artifact_id, actor)
        updates: dict = {"updated_at": _utcnow()}
        if title is not None:
            updates["title"] = title
        if language is not None:
            updates["language"] = language
        artifact = artifact.model_copy(update=updates)
        self._artifacts[artifact_id] = artifact
        self.artifact_store.upsert_artifact(artifact)
        return artifact

    def queue_canvas_pin(self, conversation_id: UUID, pin: dict[str, Any]) -> None:
        self.artifact_store.queue_canvas_pin(conversation_id, pin)

    def pending_canvas_pins(self, conversation_id: UUID) -> list[dict[str, Any]]:
        return self.artifact_store.list_canvas_pins(conversation_id)

    def consume_canvas_pins(self, conversation_id: UUID) -> list[dict[str, Any]]:
        return self.artifact_store.consume_canvas_pins(conversation_id)

    def _require(self, artifact_id: UUID, actor: UUID) -> Artifact:
        artifact = self._artifacts.get(artifact_id)
        if artifact is None:
            artifact = self.artifact_store.get_artifact(artifact_id)
            if artifact is not None:
                self._artifacts[artifact_id] = artifact
                self._versions[artifact_id] = self.artifact_store.list_versions(artifact_id)
        if artifact is None:
            raise NotFoundError(f"Unknown artifact {artifact_id}")
        if artifact.profile_id != actor:
            raise IsolationError(
                f"Profile {actor} cannot access artifact owned by {artifact.profile_id}"
            )
        return artifact
