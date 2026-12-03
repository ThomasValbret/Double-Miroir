"""Audio transcription — preview stub + live ASR resolution.

Backward-compatible alias: StubTranscriptionProvider == PreviewTranscriptionProvider.
"""

from __future__ import annotations

from double_miroir.app.multimodal.asr import (
    OpenAIWhisperTranscriptionProvider,
    PreviewTranscriptionProvider,
    TranscriptionProvider,
    UnavailableTranscriptionProvider,
    asr_status,
    resolve_asr,
)

# Historical name — preview only, never a qualified engine result.
StubTranscriptionProvider = PreviewTranscriptionProvider

__all__ = [
    "StubTranscriptionProvider",
    "PreviewTranscriptionProvider",
    "UnavailableTranscriptionProvider",
    "OpenAIWhisperTranscriptionProvider",
    "TranscriptionProvider",
    "asr_status",
    "resolve_asr",
]
