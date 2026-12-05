"""Connector service — OAuth stubs, incremental sync, revoke, ACL, resync.

Real network OAuth is stubbed: tokens become opaque handles. Sync produces
untrusted Source rows tagged with the connector's profile/project ACL.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID, uuid4

from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import (
    Connector,
    ConnectorKind,
    ConnectorStatus,
    ConnectorSyncKind,
    ConnectorSyncReceipt,
    Source,
    SourceKind,
)
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError

# Minimal privilege scopes per connector kind (stubs — no live OAuth).
MINIMAL_SCOPES: dict[ConnectorKind, list[str]] = {
    ConnectorKind.CALENDAR: ["calendar.events.readonly"],
    ConnectorKind.MAIL: ["mail.metadata.readonly"],
    ConnectorKind.DRIVE: ["drive.files.metadata.readonly"],
    ConnectorKind.CHAT: ["chat.channels.readonly"],
    ConnectorKind.LOCAL_FOLDER: ["filesystem.readonly"],
    ConnectorKind.NOTION: ["notion.pages.readonly"],
    ConnectorKind.OTHER: ["openid", "profile"],
}


class ConnectorService:
    """In-process connector registry + sync worker stub."""

    def __init__(self, *, evidence: EvidenceRegister | None = None) -> None:
        self._connectors: dict[UUID, Connector] = {}
        self._syncs: list[ConnectorSyncReceipt] = []
        # Simulated remote item store: connector_id -> list of payload dicts
        self._remote: dict[UUID, list[dict[str, Any]]] = {}
        self.evidence = evidence if evidence is not None else EvidenceRegister()

    def connect(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        provider_name: str,
        kind: ConnectorKind = ConnectorKind.OTHER,
        project_id: UUID | None = None,
        requested_scopes: Sequence[str] | None = None,
        source_acl: dict[str, Any] | None = None,
    ) -> Connector:
        if actor != profile_id:
            raise IsolationError("Connector connect ACL: actor must equal profile_id")
        minimal = list(MINIMAL_SCOPES.get(kind, MINIMAL_SCOPES[ConnectorKind.OTHER]))
        requested = list(requested_scopes) if requested_scopes else minimal
        # Policy: never grant more than the minimal catalog for this kind.
        for scope in requested:
            if scope not in minimal and not scope.startswith("openid"):
                raise PolicyDeniedError(
                    f"Scope '{scope}' exceeds minimal privileges for {kind.value}"
                )
        scopes = [s for s in requested if s in minimal or s.startswith("openid")]
        if not scopes:
            scopes = minimal
        handle = f"oauth-stub:{provider_name}:{uuid4().hex[:12]}"
        acl = {
            "profile_id": str(profile_id),
            "project_id": str(project_id) if project_id else None,
            **(source_acl or {}),
        }
        connector = Connector(
            profile_id=profile_id,
            project_id=project_id,
            kind=kind,
            provider_name=provider_name,
            scopes=scopes,
            status=ConnectorStatus.CONNECTED,
            oauth_handle=handle,
            sync_cursor="0",
            source_acl=acl,
        )
        self._connectors[connector.id] = connector
        self._remote.setdefault(connector.id, [])
        return connector

    def seed_remote_items(
        self,
        connector_id: UUID,
        items: list[dict[str, Any]],
        *,
        actor: UUID,
    ) -> None:
        """Test/demo helper: enqueue remote payloads for the next sync."""
        connector = self._require(connector_id, actor=actor)
        if connector.status != ConnectorStatus.CONNECTED:
            raise PolicyDeniedError("Cannot seed a revoked connector")
        self._remote.setdefault(connector.id, []).extend(items)

    def sync_incremental(
        self,
        connector_id: UUID,
        *,
        actor: UUID,
    ) -> ConnectorSyncReceipt:
        connector = self._require(connector_id, actor=actor)
        if connector.status != ConnectorStatus.CONNECTED:
            raise PolicyDeniedError("Cannot sync a revoked connector")
        cursor_before = connector.sync_cursor or "0"
        try:
            start = int(cursor_before)
        except ValueError:
            start = 0
        remote = self._remote.get(connector.id, [])
        batch = remote[start:]
        source_ids: list[UUID] = []
        for idx, payload in enumerate(batch):
            source = self._ingest_source(connector, payload, ordinal=start + idx)
            source_ids.append(source.id)
        cursor_after = str(start + len(batch))
        connector.sync_cursor = cursor_after
        self._connectors[connector.id] = connector
        receipt = ConnectorSyncReceipt(
            connector_id=connector.id,
            kind=ConnectorSyncKind.INCREMENTAL,
            items_fetched=len(batch),
            cursor_before=cursor_before,
            cursor_after=cursor_after,
            source_ids=source_ids,
            ok=True,
            detail={"oauth_handle_used": connector.oauth_handle, "stub": True},
        )
        self._syncs.append(receipt)
        return receipt

    def resync(self, connector_id: UUID, *, actor: UUID) -> ConnectorSyncReceipt:
        """Full resync: reset cursor, re-ingest, re-apply source ACL."""
        connector = self._require(connector_id, actor=actor)
        if connector.status != ConnectorStatus.CONNECTED:
            raise PolicyDeniedError("Cannot resync a revoked connector")
        self._purge_connector_sources(connector)
        cursor_before = connector.sync_cursor
        connector.sync_cursor = "0"
        self._connectors[connector.id] = connector
        incremental = self.sync_incremental(connector.id, actor=actor)
        receipt = ConnectorSyncReceipt(
            connector_id=connector.id,
            kind=ConnectorSyncKind.RESYNC,
            items_fetched=incremental.items_fetched,
            cursor_before=cursor_before,
            cursor_after=incremental.cursor_after,
            source_ids=list(incremental.source_ids),
            ok=True,
            detail={"reset": True, "stub": True},
        )
        self._syncs.append(receipt)
        return receipt

    def revoke(self, connector_id: UUID, *, actor: UUID) -> Connector:
        connector = self._require(connector_id, actor=actor)
        connector.status = ConnectorStatus.REVOKED
        connector.revoked_at = datetime.now(timezone.utc)
        connector.oauth_handle = ""  # drop stub handle
        self._connectors[connector.id] = connector
        return connector

    def propagate_source_acl(
        self,
        connector_id: UUID,
        *,
        actor: UUID,
        source_acl: dict[str, Any] | None = None,
    ) -> list[Source]:
        """Re-stamp ACL from connector onto all synced sources."""
        connector = self._require(connector_id, actor=actor)
        if source_acl is not None:
            connector.source_acl = {
                "profile_id": str(connector.profile_id),
                "project_id": str(connector.project_id) if connector.project_id else None,
                **source_acl,
            }
            self._connectors[connector.id] = connector
        updated: list[Source] = []
        for source in self.evidence.list_sources():
            meta = source.metadata or {}
            if meta.get("connector_id") != str(connector.id):
                continue
            source.profile_id = connector.profile_id
            source.project_id = connector.project_id
            source.metadata = {
                **meta,
                "source_acl": dict(connector.source_acl),
                "acl_propagated": True,
            }
            self.evidence.upsert_source(source)
            updated.append(source)
        return updated

    def delete_synced_data(self, connector_id: UUID, *, actor: UUID) -> int:
        """Suppression demo: remove sources produced by this connector."""
        connector = self._require(connector_id, actor=actor)
        return self._purge_connector_sources(connector)

    def get(self, connector_id: UUID, *, actor: UUID) -> Connector:
        return self._require(connector_id, actor=actor)

    def list_for_profile(self, *, actor: UUID, profile_id: UUID) -> list[Connector]:
        if actor != profile_id:
            raise IsolationError("Connector list ACL: actor must equal profile_id")
        return [c for c in self._connectors.values() if c.profile_id == profile_id]

    def list_syncs(self, connector_id: UUID, *, actor: UUID) -> list[ConnectorSyncReceipt]:
        self._require(connector_id, actor=actor)
        return [s for s in self._syncs if s.connector_id == connector_id]

    # --- internals -----------------------------------------------------------

    def _require(self, connector_id: UUID, *, actor: UUID) -> Connector:
        try:
            connector = self._connectors[connector_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown connector {connector_id}") from exc
        if connector.profile_id != actor:
            raise IsolationError("Cross-profile connector access denied")
        return connector

    def _ingest_source(
        self,
        connector: Connector,
        payload: dict[str, Any],
        *,
        ordinal: int,
    ) -> Source:
        title = str(payload.get("title") or f"{connector.provider_name} item {ordinal}")
        uri = str(payload.get("uri") or f"connector://{connector.id}/{ordinal}")
        text = str(payload.get("text") or title)
        source = Source(
            uri=uri,
            title=title,
            kind=SourceKind.OTHER,
            profile_id=connector.profile_id,
            project_id=connector.project_id,
            untrusted=True,
            metadata={
                "connector_id": str(connector.id),
                "provider_name": connector.provider_name,
                "source_acl": dict(connector.source_acl),
                "ordinal": ordinal,
                "stub": True,
            },
        )
        self.evidence.add_source(source)
        self.evidence.add_span(
            source_id=source.id,
            start=0,
            end=len(text),
            text=text,
            locator=f"connector:{connector.id}:{ordinal}",
        )
        return source

    def _purge_connector_sources(self, connector: Connector) -> int:
        removed = 0
        for source in list(self.evidence.list_sources()):
            meta = source.metadata or {}
            if meta.get("connector_id") == str(connector.id):
                self.evidence.remove_source(source.id)
                removed += 1
        return removed
