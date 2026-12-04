"""Text-to-speech — real OpenAI TTS when keyed, else explicit non-playable preview."""

from __future__ import annotations

import hashlib
import os
from typing import Any, Protocol
from uuid import UUID

import httpx

from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.domain.entities import MediaArtifact, MediaModality
from double_miroir.domain.permissions import assert_untrusted_payload


class TTSProvider(Protocol):
    name: str
    status: str  # live | preview | unavailable
    playable: bool

    def synthesize(
        self,
        text: str,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        voice: str = "neutral",
    ) -> MediaArtifact: ...

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]: ...


class StubTTSProvider:
    """Local stub — NOT playable audio (STUB_WAV marker bytes)."""

    name = "tts-stub"
    status = "preview"
    playable = False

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
            mime_type="application/x-dm-tts-stub",
            provider=self.name,
            untrusted=True,
            metadata={
                "op": "tts",
                "voice": voice,
                "text": text,
                "stub": True,
                "playable": False,
                "status": self.status,
            },
        )

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]:
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "preview": True,
            "playable": False,
            "status": self.status,
            "tool": "audio.tts",
            "media": artifact.model_dump(mode="json"),
        }


class UnavailableTTSProvider:
    name = "tts-unavailable"
    status = "unavailable"
    playable = False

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
        digest = hashlib.sha256(f"tts-unavail:{voice}:{text}".encode()).hexdigest()
        return MediaArtifact(
            profile_id=profile_id,
            project_id=project_id,
            run_id=run_id,
            modality=MediaModality.AUDIO,
            title="TTS unavailable",
            content_ref="",
            content_hash=digest,
            mime_type="application/octet-stream",
            provider=self.name,
            untrusted=True,
            metadata={
                "op": "tts",
                "voice": voice,
                "text": text,
                "stub": False,
                "playable": False,
                "status": self.status,
                "error": "TTS backend unavailable",
            },
        )

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]:
        return {
            "ok": False,
            "untrusted": True,
            "stub": False,
            "preview": False,
            "playable": False,
            "status": self.status,
            "tool": "audio.tts",
            "error": (artifact.metadata or {}).get("error") or "TTS unavailable",
            "media": artifact.model_dump(mode="json"),
        }


class OpenAITTSProvider:
    """OpenAI Audio Speech API — returns real WAV bytes (playable)."""

    name = "openai-tts"
    status = "live"
    playable = True

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "tts-1",
        base_url: str = "https://api.openai.com/v1",
        store: ObjectStoreStub | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.store = store or ObjectStoreStub()
        self._client = client

    def synthesize(
        self,
        text: str,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        voice: str = "alloy",
    ) -> MediaArtifact:
        assert_untrusted_payload({"text": text}, source="audio.tts")
        voice_eff = voice if voice not in {"", "neutral"} else "alloy"
        client = self._client or httpx.Client(timeout=60.0)
        owns = self._client is None
        try:
            resp = client.post(
                f"{self.base_url}/audio/speech",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "input": text[:4096],
                    "voice": voice_eff,
                    "response_format": "wav",
                },
            )
            if resp.status_code >= 400:
                digest = hashlib.sha256(f"tts-fail:{text}".encode()).hexdigest()
                return MediaArtifact(
                    profile_id=profile_id,
                    project_id=project_id,
                    run_id=run_id,
                    modality=MediaModality.AUDIO,
                    title="TTS error",
                    content_ref="",
                    content_hash=digest,
                    mime_type="application/octet-stream",
                    provider=self.name,
                    untrusted=True,
                    metadata={
                        "op": "tts",
                        "voice": voice_eff,
                        "text": text,
                        "stub": False,
                        "playable": False,
                        "status": "unavailable",
                        "error": f"HTTP {resp.status_code}",
                        "model": self.model,
                    },
                )
            payload = resp.content
            digest = hashlib.sha256(payload).hexdigest()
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
                metadata={
                    "op": "tts",
                    "voice": voice_eff,
                    "text": text,
                    "stub": False,
                    "playable": True,
                    "status": "live",
                    "model": self.model,
                    "byte_size": len(payload),
                },
            )
        finally:
            if owns:
                client.close()

    def as_public(self, artifact: MediaArtifact) -> dict[str, Any]:
        meta = artifact.metadata or {}
        playable = bool(meta.get("playable"))
        return {
            "ok": playable,
            "untrusted": True,
            "stub": False,
            "preview": not playable,
            "playable": playable,
            "status": meta.get("status") or ("live" if playable else "unavailable"),
            "tool": "audio.tts",
            "provider": self.name,
            "model": meta.get("model"),
            "media": artifact.model_dump(mode="json"),
            "error": meta.get("error"),
        }


def tts_status() -> dict[str, Any]:
    """Honest capability status for TTS (playable only when real audio)."""
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    mode = (os.environ.get("DM_TTS_MODE") or "auto").strip().lower()
    if mode in {"unavailable", "off", "none"}:
        return {
            "status": "unavailable",
            "provider": "tts-unavailable",
            "playable": False,
            "detail": "DM_TTS_MODE=unavailable",
            "demo_stub": False,
        }
    if mode in {"preview", "stub"}:
        return {
            "status": "preview",
            "provider": "tts-stub",
            "playable": False,
            "detail": "Prévisualisation locale — octets non jouables (pas un WAV réel)",
            "demo_stub": True,
        }
    if key and mode in {"auto", "live", "openai"}:
        return {
            "status": "harness" if mode == "auto" else "qualified",
            "provider": "openai-tts",
            "model": (os.environ.get("DM_TTS_MODEL") or "tts-1").strip(),
            "playable": True,
            "detail": "OpenAI TTS branché — audio WAV jouable lorsque la clé est présente",
            "demo_stub": False,
        }
    return {
        "status": "preview",
        "provider": "tts-stub",
        "playable": False,
        "detail": "Pas de backend TTS — prévisualisation non jouable uniquement",
        "demo_stub": True,
    }


def resolve_tts(*, store: ObjectStoreStub | None = None) -> TTSProvider:
    info = tts_status()
    status = info["status"]
    if status == "unavailable":
        return UnavailableTTSProvider()
    if info.get("provider") == "openai-tts":
        key = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if key:
            return OpenAITTSProvider(
                api_key=key,
                model=str(info.get("model") or "tts-1"),
                base_url=(
                    os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
                ).strip(),
                store=store,
            )
    return StubTTSProvider(store=store)
