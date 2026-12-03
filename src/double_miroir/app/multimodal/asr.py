"""ASR resolution — real Whisper when keyed, else explicit preview/unavailable.

Never present a stub transcript as a qualified engine result.
"""

from __future__ import annotations

import hashlib
import io
import os
from typing import Any, Protocol
from uuid import UUID

import httpx

from double_miroir.domain.permissions import assert_untrusted_payload


class TranscriptionProvider(Protocol):
    name: str
    status: str  # live | preview | unavailable

    def transcribe(
        self,
        *,
        audio_ref: str,
        language: str = "en",
        profile_id: UUID | None = None,
        audio_bytes: bytes | None = None,
        mime_type: str = "audio/wav",
        filename: str = "audio.wav",
    ) -> dict[str, Any]: ...


class PreviewTranscriptionProvider:
    """Local deterministic preview — never labeled as a real ASR result."""

    name = "asr-preview"
    status = "preview"

    def transcribe(
        self,
        *,
        audio_ref: str,
        language: str = "en",
        profile_id: UUID | None = None,
        audio_bytes: bytes | None = None,
        mime_type: str = "audio/wav",
        filename: str = "audio.wav",
    ) -> dict[str, Any]:
        assert_untrusted_payload({"audio_ref": audio_ref}, source="audio.transcribe")
        digest = hashlib.sha256(audio_ref.encode()).hexdigest()[:12]
        text = (
            f"[prévisualisation ASR {digest}] Audio {filename} "
            f"(lang={language}) — stub local, non qualifié."
        )
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "preview": True,
            "status": self.status,
            "origin": "preview",
            "tool": "audio.transcribe",
            "provider": self.name,
            "model": None,
            "audio_ref": audio_ref,
            "language": language,
            "text": text,
            "segments": [
                {"start_ms": 0, "end_ms": 1500, "text": text, "untrusted": True},
            ],
            "profile_id": str(profile_id) if profile_id else None,
        }


class UnavailableTranscriptionProvider:
    name = "asr-unavailable"
    status = "unavailable"

    def transcribe(
        self,
        *,
        audio_ref: str,
        language: str = "en",
        profile_id: UUID | None = None,
        audio_bytes: bytes | None = None,
        mime_type: str = "audio/wav",
        filename: str = "audio.wav",
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "untrusted": True,
            "stub": False,
            "preview": False,
            "status": self.status,
            "origin": "unavailable",
            "tool": "audio.transcribe",
            "provider": self.name,
            "model": None,
            "audio_ref": audio_ref,
            "language": language,
            "text": "",
            "segments": [],
            "profile_id": str(profile_id) if profile_id else None,
            "error": "ASR backend unavailable",
        }


class OpenAIWhisperTranscriptionProvider:
    """OpenAI Audio Transcriptions API (Whisper)."""

    name = "openai-whisper"
    status = "live"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "whisper-1",
        base_url: str = "https://api.openai.com/v1",
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._client = client

    def transcribe(
        self,
        *,
        audio_ref: str,
        language: str = "en",
        profile_id: UUID | None = None,
        audio_bytes: bytes | None = None,
        mime_type: str = "audio/wav",
        filename: str = "audio.wav",
    ) -> dict[str, Any]:
        assert_untrusted_payload({"audio_ref": audio_ref}, source="audio.transcribe")
        if not audio_bytes:
            return {
                "ok": False,
                "untrusted": True,
                "status": "unavailable",
                "origin": "engine",
                "provider": self.name,
                "model": self.model,
                "text": "",
                "error": "audio_bytes required for live ASR",
            }
        client = self._client or httpx.Client(timeout=60.0)
        owns = self._client is None
        try:
            files = {
                "file": (filename or "audio.wav", io.BytesIO(audio_bytes), mime_type or "audio/wav"),
            }
            data = {"model": self.model}
            if language:
                data["language"] = language[:2] if len(language) > 2 else language
            resp = client.post(
                f"{self.base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                files=files,
                data=data,
            )
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "untrusted": True,
                    "status": "unavailable",
                    "origin": "engine",
                    "provider": self.name,
                    "model": self.model,
                    "text": "",
                    "error": f"HTTP {resp.status_code}",
                }
            payload = resp.json()
            text = str(payload.get("text") or "").strip()
            return {
                "ok": True,
                "untrusted": True,
                "stub": False,
                "preview": False,
                "status": "live",
                "origin": "engine",
                "tool": "audio.transcribe",
                "provider": self.name,
                "model": self.model,
                "audio_ref": audio_ref,
                "language": language,
                "text": text,
                "segments": [
                    {"start_ms": 0, "end_ms": None, "text": text, "untrusted": True},
                ]
                if text
                else [],
                "profile_id": str(profile_id) if profile_id else None,
                "raw": {"has_text": bool(text)},
            }
        finally:
            if owns:
                client.close()


def asr_status() -> dict[str, Any]:
    """Honest capability status for ASR (not TTS realtime)."""
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    mode = (os.environ.get("DM_ASR_MODE") or "auto").strip().lower()
    if mode in {"unavailable", "off", "none"}:
        return {
            "status": "unavailable",
            "provider": "asr-unavailable",
            "detail": "DM_ASR_MODE=unavailable",
            "demo_stub": False,
        }
    if mode in {"preview", "stub"}:
        return {
            "status": "preview",
            "provider": "asr-preview",
            "detail": "Prévisualisation locale — non présentée comme transcription réelle",
            "demo_stub": True,
        }
    if key and mode in {"auto", "live", "openai", "whisper"}:
        return {
            "status": "harness" if mode == "auto" else "qualified",
            "provider": "openai-whisper",
            "model": (os.environ.get("DM_ASR_MODEL") or "whisper-1").strip(),
            "detail": "OpenAI Whisper branché lorsque la clé est présente",
            "demo_stub": False,
        }
    return {
        "status": "preview",
        "provider": "asr-preview",
        "detail": "Pas de backend ASR — prévisualisation uniquement",
        "demo_stub": True,
    }


def resolve_asr() -> TranscriptionProvider:
    info = asr_status()
    status = info["status"]
    if status == "unavailable":
        return UnavailableTranscriptionProvider()
    if info.get("provider") == "openai-whisper":
        key = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if key:
            return OpenAIWhisperTranscriptionProvider(
                api_key=key,
                model=str(info.get("model") or "whisper-1"),
                base_url=(
                    os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
                ).strip(),
            )
    return PreviewTranscriptionProvider()
