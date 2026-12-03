"""PostgreSQL persistence for application API tokens (Lot 5)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID


class PostgresApiTokenStore:
    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert(self, row: dict[str, Any]) -> None:
        self.pg.execute(
            """
            INSERT INTO api_tokens (
              id, account_id, profile_id, name, token_prefix, token_hash, fingerprint,
              scopes, rate_limit_per_minute, expires_at, revoked_at, last_used_at, created_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s,
              %s::jsonb, %s, %s, %s, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              name = EXCLUDED.name,
              scopes = EXCLUDED.scopes,
              rate_limit_per_minute = EXCLUDED.rate_limit_per_minute,
              expires_at = EXCLUDED.expires_at,
              revoked_at = EXCLUDED.revoked_at,
              last_used_at = EXCLUDED.last_used_at
            """,
            (
                str(row["id"]),
                str(row["account_id"]),
                str(row["profile_id"]),
                str(row.get("name") or ""),
                str(row["token_prefix"]),
                str(row["token_hash"]),
                str(row["fingerprint"]),
                json.dumps(row.get("scopes") or {}),
                row.get("rate_limit_per_minute"),
                row.get("expires_at"),
                row.get("revoked_at"),
                row.get("last_used_at"),
                row["created_at"],
            ),
        )

    def get_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        rows = self.pg.fetchall(
            """
            SELECT id, account_id, profile_id, name, token_prefix, token_hash, fingerprint,
                   scopes, rate_limit_per_minute, expires_at, revoked_at, last_used_at, created_at
            FROM api_tokens WHERE token_hash = %s
            """,
            (token_hash,),
        )
        if not rows:
            return None
        return _row_to_dict(rows[0])

    def list_for_profile(self, profile_id: UUID) -> list[dict[str, Any]]:
        rows = self.pg.fetchall(
            """
            SELECT id, account_id, profile_id, name, token_prefix, token_hash, fingerprint,
                   scopes, rate_limit_per_minute, expires_at, revoked_at, last_used_at, created_at
            FROM api_tokens
            WHERE profile_id = %s
            ORDER BY created_at DESC
            """,
            (str(profile_id),),
        )
        return [_row_to_dict(r) for r in rows]

    def revoke(self, token_id: UUID, *, revoked_at: datetime) -> None:
        self.pg.execute(
            "UPDATE api_tokens SET revoked_at = %s WHERE id = %s",
            (revoked_at, str(token_id)),
        )

    def touch(self, token_id: UUID, *, last_used_at: datetime) -> None:
        self.pg.execute(
            "UPDATE api_tokens SET last_used_at = %s WHERE id = %s",
            (last_used_at, str(token_id)),
        )


def _row_to_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    scopes = row[7]
    if isinstance(scopes, str):
        scopes = json.loads(scopes)
    return {
        "id": UUID(str(row[0])),
        "account_id": UUID(str(row[1])),
        "profile_id": UUID(str(row[2])),
        "name": str(row[3] or ""),
        "token_prefix": str(row[4]),
        "token_hash": str(row[5]),
        "fingerprint": str(row[6]),
        "scopes": dict(scopes or {}),
        "rate_limit_per_minute": row[8],
        "expires_at": row[9],
        "revoked_at": row[10],
        "last_used_at": row[11],
        "created_at": row[12],
    }
