"""Explicit read-only model discovery; no completion, no persisted changes."""
from __future__ import annotations

import json
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from double_miroir.app.connections.materialize import materialize_provider
from double_miroir.app.connections.service import ConnectionService
from double_miroir.domain.errors import DomainError

MAX_BYTES = 2 * 1024 * 1024
MAX_MODELS = 5000
MAX_PAGES = 5


def discover_models(connections: ConnectionService, connection_id: UUID, actor: UUID,
                    *, client: httpx.Client | None = None) -> dict:
    conn = connections.require_owner(connection_id, profile_id=actor, allow_shared=True)
    if not conn.enabled:
        raise DomainError("Connexion désactivée.")
    provider = materialize_provider(connections, conn)
    base = provider.base_url
    try:
        url = urlsplit(base)
        port = url.port
    except ValueError:
        raise DomainError("Endpoint de découverte invalide.") from None
    if (not url.hostname or url.username or url.password or url.query or url.fragment
            or not (url.scheme == "https" or
                    (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"}))):
        raise DomainError("Endpoint de découverte non autorisé.")
    if url.hostname.endswith(".onion"):
        raise DomainError("Endpoint de découverte non autorisé.")
    headers = {"Accept": "application/json"}
    if conn.kind == "anthropic":
        headers.update({"x-api-key": provider.api_key, "anthropic-version": provider.api_version})
    elif conn.kind == "gemini":
        headers["x-goog-api-key"] = provider.api_key
    elif provider.api_key:
        headers["Authorization"] = "Bearer " + provider.api_key
    endpoint = base.rstrip("/") + ("/v1/models" if conn.kind == "anthropic" and
                                    not url.path.rstrip("/").endswith("/v1") else "/models")
    models: set[str] = set()
    params: dict[str, str] = {}
    seen: set[str] = set()
    truncated = False
    owns = client is None
    if client is None:
        client = httpx.Client(timeout=10, follow_redirects=False)
    try:
        for page in range(MAX_PAGES):
            with client.stream("GET", endpoint, headers=headers, params=params,
                               follow_redirects=False, timeout=10) as response:
                if response.status_code != 200:
                    raise DomainError(f"Catalogue indisponible (HTTP {response.status_code}).")
                payload = bytearray()
                for chunk in response.iter_bytes():
                    payload.extend(chunk)
                    if len(payload) > MAX_BYTES:
                        raise DomainError("Catalogue trop volumineux.")
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError("invalid catalog")
            rows = data.get("models" if conn.kind == "gemini" else "data")
            if not isinstance(rows, list):
                raise ValueError("invalid catalog rows")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if conn.kind == "gemini":
                    if "generateContent" not in (row.get("supportedGenerationMethods") or []):
                        continue
                    ident = row.get("name")
                    if isinstance(ident, str) and ident.startswith("models/"):
                        ident = ident[len("models/"):]
                else:
                    ident = row.get("id")
                if isinstance(ident, str) and 0 < len(ident) <= 512 and ident.strip() == ident and ident.isprintable():
                    models.add(ident)
                if len(models) >= MAX_MODELS:
                    truncated = True
                    break
            if truncated:
                break
            if conn.kind == "gemini":
                cursor, key = data.get("nextPageToken"), "pageToken"
            elif conn.kind == "anthropic" and data.get("has_more"):
                cursor, key = data.get("last_id"), "after_id"
                if not cursor:
                    raise ValueError("missing cursor")
            else:
                cursor, key = None, ""
            if not cursor:
                break
            if not isinstance(cursor, str) or len(cursor) > 2048 or cursor in seen:
                raise ValueError("invalid cursor")
            seen.add(cursor)
            params = {key: cursor}
            if page == MAX_PAGES - 1:
                truncated = True
    except (httpx.HTTPError, ValueError, TypeError):
        # Never echo HTTP body, URL, credentials or provider exception.
        raise DomainError("Catalogue fournisseur inaccessible ou réponse invalide.") from None
    finally:
        if owns:
            client.close()
    current = connections.require_owner(connection_id, profile_id=actor, allow_shared=True)
    if not current.enabled or current.revision != conn.revision:
        raise DomainError("Connexion modifiée pendant la découverte ; recommencer.")
    return {"connection_id": str(conn.id), "revision": conn.revision,
            "models": sorted(models), "truncated": truncated,
            "inference_verified": False}
