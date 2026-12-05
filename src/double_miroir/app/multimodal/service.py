"""Facade for multimodal stubs wired through tools / workers."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.multimodal.images import StubImageProvider
from double_miroir.app.multimodal.transcription import StubTranscriptionProvider
from double_miroir.app.multimodal.tts import StubTTSProvider, resolve_tts
from double_miroir.app.multimodal.voice import VoiceConversationService
from double_miroir.domain.entities import MediaArtifact
from double_miroir.domain.errors import IsolationError, NotFoundError


class MultimodalService:
    """Stores media artefacts with profile ACL; TTS resolves real/playable when keyed."""

    def __init__(
        self,
        *,
        images: StubImageProvider | None = None,
        asr: StubTranscriptionProvider | None = None,
        tts: StubTTSProvider | None = None,
        voice: VoiceConversationService | None = None,
        media_store: Any | None = None,
        object_store: Any | None = None,
    ) -> None:
        self.media_store = media_store
        self.images = images or StubImageProvider(store=object_store)
        self.asr = asr or StubTranscriptionProvider()
        self.tts = tts if tts is not None else resolve_tts(store=object_store)
        self.voice = voice or VoiceConversationService(asr=self.asr, tts=self.tts)
        self._media: dict[UUID, MediaArtifact] = {}

    def _store(self, artifact: MediaArtifact) -> MediaArtifact:
        if self.media_store is not None:
            self.media_store.put(artifact)
        else:
            self._media[artifact.id] = artifact
        return artifact

    def get_media(self, media_id: UUID, *, actor: UUID) -> MediaArtifact:
        art = self.media_store.get(media_id) if self.media_store is not None else self._media.get(media_id)
        if art is None:
            raise NotFoundError(f"Unknown media artifact {media_id}")
        if art.profile_id != actor:
            raise IsolationError("Cross-profile media access denied")
        return art

    def generate_image(
        self,
        prompt: str,
        *,
        actor: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        size: str = "512x512",
    ) -> dict[str, Any]:
        art = self.images.generate(
            prompt,
            profile_id=actor,
            project_id=project_id,
            run_id=run_id,
            size=size,
        )
        self._store(art)
        out = self.images.as_public(art)
        out["tool"] = "image.generate"
        return out

    def edit_image(
        self,
        *,
        actor: UUID,
        source_ref: str | None = None,
        media_id: UUID | None = None,
        instruction: str,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> dict[str, Any]:
        ref = source_ref
        if media_id is not None:
            prior = self.get_media(media_id, actor=actor)
            ref = prior.content_ref
        if not ref:
            return {"ok": False, "untrusted": True, "error": "source_ref or media_id required"}
        art = self.images.edit(
            source_ref=ref,
            instruction=instruction,
            profile_id=actor,
            project_id=project_id,
            run_id=run_id,
        )
        self._store(art)
        out = self.images.as_public(art)
        out["tool"] = "image.edit"
        return out

    def transcribe(
        self,
        *,
        audio_ref: str,
        actor: UUID | None = None,
        language: str = "en",
    ) -> dict[str, Any]:
        return self.asr.transcribe(
            audio_ref=audio_ref,
            language=language,
            profile_id=actor,
        )

    def synthesize(
        self,
        text: str,
        *,
        actor: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        voice: str = "neutral",
    ) -> dict[str, Any]:
        art = self.tts.synthesize(
            text,
            profile_id=actor,
            project_id=project_id,
            run_id=run_id,
            voice=voice,
        )
        self._store(art)
        return self.tts.as_public(art)
