"""Image generation / edit — stub providers (realistic refs, no live backends)."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID, uuid4

from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.domain.entities import MediaArtifact, MediaModality
from double_miroir.domain.permissions import assert_untrusted_payload


class StubImageProvider:
    """Produces deterministic placeholder image bytes + object-store refs."""

    name = "image-stub"

    def __init__(self, store: ObjectStoreStub | None = None) -> None:
        self.store = store or ObjectStoreStub()

    def generate(
        self,
        prompt: str,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        size: str = "512x512",
    ) -> MediaArtifact:
        assert_untrusted_payload({"prompt": prompt}, source="image.generate")
        digest = hashlib.sha256(f"gen:{prompt}:{size}".encode()).hexdigest()
        # Minimal PNG-like stub payload (not a real image decoder dependency).
        payload = f"STUB_PNG:{digest}:{prompt[:120]}".encode()
        ref = self.store.put(f"media/images/{digest[:16]}.png", payload)
        return MediaArtifact(
            profile_id=profile_id,
            project_id=project_id,
            run_id=run_id,
            modality=MediaModality.IMAGE,
            title=f"Generated: {prompt[:48]}",
            content_ref=ref,
            content_hash=digest,
            mime_type="image/png",
            provider=self.name,
            untrusted=True,
            metadata={"op": "generate", "size": size, "prompt": prompt, "stub": True},
        )

    def edit(
        self,
        *,
        source_ref: str,
        instruction: str,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> MediaArtifact:
        assert_untrusted_payload(
            {"source_ref": source_ref, "instruction": instruction},
            source="image.edit",
        )
        digest = hashlib.sha256(f"edit:{source_ref}:{instruction}".encode()).hexdigest()
        payload = f"STUB_PNG_EDIT:{digest}:{instruction[:120]}".encode()
        ref = self.store.put(f"media/images/{digest[:16]}-edit.png", payload)
        return MediaArtifact(
            profile_id=profile_id,
            project_id=project_id,
            run_id=run_id,
            modality=MediaModality.IMAGE,
            title=f"Edited: {instruction[:48]}",
            content_ref=ref,
            content_hash=digest,
            mime_type="image/png",
            provider=self.name,
            untrusted=True,
            metadata={
                "op": "edit",
                "source_ref": source_ref,
                "instruction": instruction,
                "stub": True,
            },
        )

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]:
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "media": artifact.model_dump(mode="json"),
        }


def new_edit_id() -> UUID:
    return uuid4()
