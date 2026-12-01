"""Text-to-speech — stub provider (object-store audio refs)."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.domain.entities import MediaArtifact, MediaModality
from double_miroir.domain.permissions import assert_untrusted_payload


class StubTTSProvider:
    name = "tts-stub"

    def __init__(self, store: ObjectStoreStub | None = None) -> None:
        self.store = store or ObjectStoreStub()

    def synthesize(
        self,
        text: str,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        voice: str = "neutral",
    ) -> MediaArtifact:
        assert_untrusted_payload({"text": text}, source="audio.tts")
        digest = hashlib.sha256(f"tts:{voice}:{text}".encode()).hexdigest()
        payload = f"STUB_WAV:{digest}:{text[:160]}".encode()
        ref = self.store.put(f"media/audio/{digest[:16]}.wav", payload)
        return MediaArtifact(
            profile_id=profile_id,
            project_id=project_id,
            run_id=run_id,
            modality=MediaModality.AUDIO,
            title=f"TTS: {text[:48]}",
            content_ref=ref,
            content_hash=digest,
            mime_type="audio/wav",
            provider=self.name,
            untrusted=True,
            metadata={"op": "tts", "voice": voice, "text": text, "stub": True},
        )

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]:
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "audio.tts",
            "media": artifact.model_dump(mode="json"),
        }
