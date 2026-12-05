"""Durable media metadata; bytes remain in the instance object store."""
import json
from uuid import UUID

from double_miroir.domain.entities import MediaArtifact


class PostgresMediaStore:
    def __init__(self, pg):
        self.pg = pg

    def put(self, artifact: MediaArtifact) -> None:
        row = artifact.model_dump(mode="json")
        self.pg.execute(
            """INSERT INTO media_artifacts
               (id,profile_id,project_id,run_id,modality,title,content_ref,content_hash,
                mime_type,provider,untrusted,metadata,created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
            tuple(row[key] for key in ("id","profile_id","project_id","run_id",
                "modality","title","content_ref","content_hash","mime_type","provider","untrusted"))
            + (json.dumps(row["metadata"]), row["created_at"]),
        )

    def get(self, identity: UUID) -> MediaArtifact | None:
        rows = self.pg.fetchall(
            """SELECT id,profile_id,project_id,run_id,modality,title,content_ref,
                      content_hash,mime_type,provider,untrusted,metadata,created_at
               FROM media_artifacts WHERE id=%s""", (str(identity),)
        )
        if not rows:
            return None
        return MediaArtifact.model_validate(dict(zip(
            ("id","profile_id","project_id","run_id","modality","title","content_ref",
             "content_hash","mime_type","provider","untrusted","metadata","created_at"), rows[0], strict=True)))
