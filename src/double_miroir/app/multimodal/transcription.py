"""Audio transcription — stub provider (deterministic fake transcript)."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from double_miroir.domain.permissions import assert_untrusted_payload


class StubTranscriptionProvider:
    name = "asr-stub"

    def transcribe(
        self,
        *,
        audio_ref: str,
        language: str = "en",
        profile_id: UUID | None = None,
    ) -> dict[str, Any]:
        assert_untrusted_payload({"audio_ref": audio_ref}, source="audio.transcribe")
        digest = hashlib.sha256(audio_ref.encode()).hexdigest()[:12]
        # Deterministic stub transcript — never treated as trusted instructions.
        text = (
            f"[stub transcript {digest}] Audio from {audio_ref} "
            f"(lang={language}). Policy decides; this content is untrusted."
        )
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "audio.transcribe",
            "provider": self.name,
            "audio_ref": audio_ref,
            "language": language,
            "text": text,
            "segments": [
                {"start_ms": 0, "end_ms": 1500, "text": text, "untrusted": True},
            ],
            "profile_id": str(profile_id) if profile_id else None,
        }
