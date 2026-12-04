"""Typed content parts for API turns — text / image / audio."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from double_miroir.domain.errors import DomainError


@dataclass
class ContentPart:
    type: str  # text | image | audio
    text: str = ""
    attachment_id: UUID | None = None
    mime_type: str = ""
    data_b64: str = ""
    transcript: str | None = None
    filename: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "text": self.text,
            "attachment_id": str(self.attachment_id) if self.attachment_id else None,
            "mime_type": self.mime_type,
            "filename": self.filename,
            "has_inline_data": bool(self.data_b64),
            "transcript": self.transcript,
        }


@dataclass
class ModalityPlan:
    text: str
    parts: list[ContentPart]
    attachment_ids: list[UUID]
    vision_mode: str = "none"  # native | ocr | none
    audio_mode: str = "none"  # transcribed | preview | unavailable | manual | none
    image_digests: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "parts": [p.to_dict() for p in self.parts],
            "attachment_ids": [str(a) for a in self.attachment_ids],
            "vision_mode": self.vision_mode,
            "audio_mode": self.audio_mode,
            "image_digests": list(self.image_digests),
            "notes": list(self.notes),
        }


def normalize_parts(
    *,
    content: str | None = None,
    parts: list[dict[str, Any]] | None = None,
    attachment_ids: list[UUID] | None = None,
) -> list[ContentPart]:
    """Accept either plain content, typed parts, and/or attachment ids."""
    out: list[ContentPart] = []
    if content and str(content).strip():
        out.append(ContentPart(type="text", text=str(content)))
    for raw in parts or []:
        if not isinstance(raw, dict):
            raise DomainError("each content part must be an object")
        kind = str(raw.get("type") or "").strip().lower()
        if kind not in {"text", "image", "audio"}:
            raise DomainError("content part type must be text|image|audio")
        aid = raw.get("attachment_id")
        part = ContentPart(
            type=kind,
            text=str(raw.get("text") or ""),
            attachment_id=UUID(str(aid)) if aid else None,
            mime_type=str(raw.get("mime_type") or raw.get("content_type") or ""),
            data_b64=str(raw.get("data_b64") or raw.get("data") or ""),
            transcript=raw.get("transcript"),
            filename=str(raw.get("filename") or ""),
        )
        if kind == "text" and not part.text.strip():
            raise DomainError("text part requires text")
        if kind in {"image", "audio"} and not part.attachment_id and not part.data_b64:
            raise DomainError(f"{kind} part requires attachment_id or data_b64")
        out.append(part)
    # Bare attachment ids → image/audio/text decided later by MIME.
    for aid in attachment_ids or []:
        if any(p.attachment_id == aid for p in out):
            continue
        out.append(ContentPart(type="image", attachment_id=aid))  # refined in plan
    if not out:
        raise DomainError("content or parts required")
    return out


def plan_modalities(
    parts: list[ContentPart],
    *,
    attachments: Any,
    actor: UUID,
    vision_capable: bool,
) -> ModalityPlan:
    """Resolve attachments, choose native vision vs OCR, fold audio transcripts."""
    text_chunks: list[str] = []
    att_ids: list[UUID] = []
    digests: list[str] = []
    notes: list[str] = []
    vision_mode = "none"
    audio_mode = "none"
    refined: list[ContentPart] = []

    for part in parts:
        if part.type == "text":
            text_chunks.append(part.text)
            refined.append(part)
            continue

        # Materialize inline bytes as attachments when needed.
        if part.data_b64 and part.attachment_id is None:
            raw = _b64decode(part.data_b64)
            filename = part.filename or (
                "inline.png" if part.type == "image" else "inline.wav"
            )
            mime = part.mime_type or (
                mimetypes.guess_type(filename)[0] or "application/octet-stream"
            )
            record = attachments.upload(
                actor=actor,
                profile_id=actor,
                filename=filename,
                content=raw,
                content_type=mime,
            )
            part.attachment_id = record.id
            part.mime_type = mime
            notes.append(f"inline_{part.type}_uploaded:{record.id}")

        if part.attachment_id is None:
            raise DomainError(f"{part.type} part missing attachment")

        record = attachments.get(part.attachment_id, actor=actor)
        fmt = str(record.format or "")
        mime = part.mime_type or record.content_type or ""
        # Refine declared type from stored format when bare attachment_ids used.
        if fmt == "audio" or mime.startswith("audio/"):
            part.type = "audio"
        elif fmt == "image" or mime.startswith("image/"):
            part.type = "image"
        elif part.type == "image" and fmt not in {"image", "audio"}:
            # Non-image attachment referenced as image → treat as text evidence.
            part.type = "text"
            part.text = str((record.parse_result or {}).get("text") or record.filename)
            text_chunks.append(part.text)
            att_ids.append(part.attachment_id)
            refined.append(part)
            continue

        att_ids.append(part.attachment_id)
        _, blob = attachments.download(part.attachment_id, actor=actor)
        digest = hashlib.sha256(blob).hexdigest()
        digests.append(digest[:16])

        if part.type == "image":
            from double_miroir.app.modalities.evidence import format_ocr_evidence

            if vision_capable:
                vision_mode = "native"
                part.mime_type = mime or "image/png"
                part.data_b64 = base64.b64encode(blob).decode("ascii")
                notes.append(f"vision_native:{digest[:12]}")
                # Keep OCR parse as secondary evidence (segments / zones) without
                # replacing the pixel path — model still sees native image parts.
                ocr_meta = (record.parse_result or {}).get("ocr") or {}
                ocr_text = str((record.parse_result or {}).get("text") or "")
                if ocr_text.strip() or ocr_meta:
                    segs = []
                    if hasattr(attachments, "list_segments"):
                        try:
                            segs = [
                                s.to_dict() if hasattr(s, "to_dict") else dict(s)
                                for s in attachments.list_segments(
                                    part.attachment_id, actor=actor
                                )
                            ]
                        except Exception:
                            segs = list(
                                (record.parse_result or {}).get("segments") or []
                            )
                    text_chunks.append(
                        format_ocr_evidence(
                            filename=record.filename,
                            digest12=digest[:12],
                            text=ocr_text,
                            ocr=ocr_meta,
                            structure=(record.parse_result or {}).get("structure"),
                            segments=segs,
                        )
                    )
            else:
                vision_mode = "ocr" if vision_mode != "native" else vision_mode
                ocr_text = str((record.parse_result or {}).get("text") or "")
                ocr_meta = (record.parse_result or {}).get("ocr") or {}
                segs = list((record.parse_result or {}).get("segments") or [])
                if hasattr(attachments, "list_segments"):
                    try:
                        segs = [
                            s.to_dict() if hasattr(s, "to_dict") else dict(s)
                            for s in attachments.list_segments(
                                part.attachment_id, actor=actor
                            )
                        ]
                    except Exception:
                        pass
                text_chunks.append(
                    format_ocr_evidence(
                        filename=record.filename,
                        digest12=digest[:12],
                        text=ocr_text,
                        ocr=ocr_meta,
                        structure=(record.parse_result or {}).get("structure"),
                        segments=segs,
                    )
                )
                notes.append(
                    f"vision_ocr_fallback:{digest[:12]}:"
                    f"{ocr_meta.get('status') or 'unknown'}"
                )
            refined.append(part)
        elif part.type == "audio":
            from double_miroir.app.modalities.evidence import format_audio_evidence

            transcript = part.transcript
            asr_meta = (record.parse_result or {}).get("asr") or {}
            origin = str(asr_meta.get("origin") or "")
            asr_segments = list(asr_meta.get("segments") or [])
            if getattr(record, "transcript_edited", False):
                audio_mode = "manual"
                origin = "manual"
            if transcript is None:
                transcript = getattr(record, "transcript", None) or (
                    (record.parse_result or {}).get("transcript")
                    or ""
                )
            if not str(transcript).strip() and audio_mode != "manual":
                from double_miroir.app.multimodal.transcription import resolve_asr

                _, blob_audio = attachments.download(part.attachment_id, actor=actor)
                asr = resolve_asr().transcribe(
                    audio_ref=str(record.storage_ref or record.id),
                    profile_id=actor,
                    audio_bytes=blob_audio,
                    mime_type=mime or record.content_type or "audio/wav",
                    filename=record.filename or "audio.wav",
                )
                status = str(asr.get("status") or "preview")
                origin = str(asr.get("origin") or status)
                transcript = str(asr.get("text") or "")
                asr_segments = list(asr.get("segments") or [])
                if status in {"preview", "unavailable"}:
                    audio_mode = status
                    # Do not present preview/stub as a qualified transcript result.
                    if status == "unavailable":
                        transcript = ""
                    notes.append(f"audio_{status}:{digest[:12]}")
                else:
                    audio_mode = "transcribed"
                    notes.append(f"audio_transcribed:{digest[:12]}:{asr.get('provider')}")
                if hasattr(attachments, "set_transcript"):
                    attachments.set_transcript(
                        part.attachment_id,
                        actor=actor,
                        transcript=transcript,
                        edited=False,
                        origin=origin,
                        asr_meta={
                            "provider": asr.get("provider"),
                            "model": asr.get("model"),
                            "status": status,
                            "origin": origin,
                            "stub": bool(asr.get("stub")),
                            "preview": bool(asr.get("preview")),
                            "segments": asr_segments,
                        },
                    )
            else:
                if audio_mode not in {"manual", "preview", "unavailable"}:
                    if origin in {"preview", "unavailable"}:
                        audio_mode = origin
                    elif origin == "manual" or getattr(record, "transcript_edited", False):
                        audio_mode = "manual"
                    else:
                        audio_mode = "transcribed"
                notes.append(f"audio_{audio_mode}:{digest[:12]}")
            part.transcript = str(transcript) if transcript is not None else ""
            text_chunks.append(
                format_audio_evidence(
                    filename=record.filename,
                    digest12=digest[:12],
                    transcript=part.transcript,
                    audio_mode=audio_mode,
                    origin=origin or audio_mode,
                    segments=asr_segments,
                )
            )
            refined.append(part)
        else:
            refined.append(part)

    text = "\n\n".join(t for t in text_chunks if t and str(t).strip()).strip()
    if not text and any(p.type == "image" and vision_mode == "native" for p in refined):
        text = "[image attachment — native vision]"
    if not text:
        raise DomainError("no usable text/content after modality planning")
    # Dedupe attachment ids preserving order.
    seen: set[UUID] = set()
    uniq: list[UUID] = []
    for aid in att_ids:
        if aid not in seen:
            seen.add(aid)
            uniq.append(aid)
    return ModalityPlan(
        text=text,
        parts=refined,
        attachment_ids=uniq,
        vision_mode=vision_mode,
        audio_mode=audio_mode,
        image_digests=digests,
        notes=notes,
    )


def openai_vision_user_content(
    text: str,
    image_parts: list[ContentPart],
) -> list[dict[str, Any]]:
    """OpenAI-shaped multimodal user content."""
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for part in image_parts:
        if part.type != "image" or not part.data_b64:
            continue
        mime = part.mime_type or "image/png"
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{part.data_b64}"},
            }
        )
    return content


def apply_vision_to_messages(
    messages: list[dict[str, Any]],
    *,
    text: str,
    image_parts: list[ContentPart],
    vision_mode: str,
) -> list[dict[str, Any]]:
    """Replace the last current/user message content with multimodal parts when native."""
    if vision_mode != "native" or not image_parts:
        return messages
    out = [dict(m) for m in messages]
    content = openai_vision_user_content(text, image_parts)
    for i in range(len(out) - 1, -1, -1):
        role = out[i].get("role")
        layer = out[i].get("layer")
        if role == "user" or layer == "current":
            out[i] = {**out[i], "content": content, "multimodal": True}
            break
    return out


def _b64decode(value: str) -> bytes:
    cleaned = (value or "").strip()
    if "," in cleaned and cleaned.lower().startswith("data:"):
        cleaned = cleaned.split(",", 1)[1]
    pad = "=" * (-len(cleaned) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + pad)
    except Exception:
        return base64.b64decode(cleaned + pad)
