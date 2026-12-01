"""Interruptible voice conversation — architecture + realistic stubs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from double_miroir.app.multimodal.transcription import StubTranscriptionProvider
from double_miroir.app.multimodal.tts import StubTTSProvider
from double_miroir.domain.entities import VoiceSession, VoiceSessionStatus
from double_miroir.domain.errors import NotFoundError, PolicyDeniedError
from double_miroir.domain.permissions import assert_untrusted_payload


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VoiceConversationService:
    """Barge-in capable voice session store (no live audio backends)."""

    def __init__(
        self,
        *,
        asr: StubTranscriptionProvider | None = None,
        tts: StubTTSProvider | None = None,
    ) -> None:
        self.asr = asr or StubTranscriptionProvider()
        self.tts = tts or StubTTSProvider()
        self._sessions: dict[UUID, VoiceSession] = {}

    def open(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
        barge_in_enabled: bool = True,
    ) -> VoiceSession:
        session = VoiceSession(
            profile_id=profile_id,
            project_id=project_id,
            run_id=run_id,
            status=VoiceSessionStatus.IDLE,
            barge_in_enabled=barge_in_enabled,
        )
        self._sessions[session.id] = session
        return session

    def get(self, session_id: UUID) -> VoiceSession:
        try:
            return self._sessions[session_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown voice session {session_id}") from exc

    def listen(self, session_id: UUID, *, audio_ref: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session.status == VoiceSessionStatus.CLOSED:
            raise PolicyDeniedError("Voice session is closed")
        assert_untrusted_payload({"audio_ref": audio_ref}, source="voice.listen")
        session = session.model_copy(
            update={"status": VoiceSessionStatus.LISTENING, "updated_at": _utcnow()}
        )
        transcript = self.asr.transcribe(
            audio_ref=audio_ref,
            profile_id=session.profile_id,
        )
        text = str(transcript.get("text", ""))
        history = list(session.history)
        history.append(
            {
                "turn": session.turn + 1,
                "role": "user",
                "audio_ref": audio_ref,
                "text": text,
                "untrusted": True,
            }
        )
        session = session.model_copy(
            update={
                "status": VoiceSessionStatus.IDLE,
                "turn": session.turn + 1,
                "last_transcript": text,
                "history": history,
                "updated_at": _utcnow(),
            }
        )
        self._sessions[session_id] = session
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "voice.listen",
            "session": session.model_dump(mode="json"),
            "transcript": transcript,
        }

    def speak(self, session_id: UUID, *, text: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session.status == VoiceSessionStatus.CLOSED:
            raise PolicyDeniedError("Voice session is closed")
        assert_untrusted_payload({"text": text}, source="voice.speak")
        session = session.model_copy(
            update={"status": VoiceSessionStatus.SPEAKING, "updated_at": _utcnow()}
        )
        media = self.tts.synthesize(
            text,
            profile_id=session.profile_id,
            project_id=session.project_id,
            run_id=session.run_id,
        )
        history = list(session.history)
        history.append(
            {
                "turn": session.turn,
                "role": "assistant",
                "text": text,
                "audio_ref": media.content_ref,
                "untrusted": False,
            }
        )
        session = session.model_copy(
            update={
                "status": VoiceSessionStatus.SPEAKING,
                "last_utterance_ref": media.content_ref,
                "history": history,
                "updated_at": _utcnow(),
            }
        )
        self._sessions[session_id] = session
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "voice.speak",
            "session": session.model_dump(mode="json"),
            "media": media.model_dump(mode="json"),
        }

    def interrupt(self, session_id: UUID, *, reason: str = "barge_in") -> dict[str, Any]:
        """Barge-in: stop speaking immediately when enabled by policy/session flag."""
        session = self.get(session_id)
        if session.status == VoiceSessionStatus.CLOSED:
            raise PolicyDeniedError("Voice session is closed")
        if not session.barge_in_enabled:
            raise PolicyDeniedError("Barge-in disabled for this session")
        if session.status != VoiceSessionStatus.SPEAKING:
            # Idempotent-ish: already idle / listening.
            return {
                "ok": True,
                "untrusted": True,
                "interrupted": False,
                "reason": "not_speaking",
                "session": session.model_dump(mode="json"),
            }
        history = list(session.history)
        history.append(
            {
                "turn": session.turn,
                "role": "system",
                "event": "interrupt",
                "reason": reason,
                "untrusted": False,
            }
        )
        session = session.model_copy(
            update={
                "status": VoiceSessionStatus.INTERRUPTED,
                "history": history,
                "updated_at": _utcnow(),
            }
        )
        # After interrupt, return to idle so listen can proceed.
        session = session.model_copy(
            update={"status": VoiceSessionStatus.IDLE, "updated_at": _utcnow()}
        )
        self._sessions[session_id] = session
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "voice.interrupt",
            "interrupted": True,
            "reason": reason,
            "session": session.model_dump(mode="json"),
        }

    def close(self, session_id: UUID) -> VoiceSession:
        session = self.get(session_id)
        updated = session.model_copy(
            update={"status": VoiceSessionStatus.CLOSED, "updated_at": _utcnow()}
        )
        self._sessions[session_id] = updated
        return updated
