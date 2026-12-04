"""File format detection and basic parsing (OCR via AttachmentPipeline when available)."""

from __future__ import annotations

import json
import mimetypes
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import Source, SourceKind, SourceSpan
from double_miroir.domain.permissions import assert_untrusted_payload


def _ocr_engine_available() -> bool:
    """True only when Pillow + pytesseract + tesseract binary resolve."""
    try:
        from PIL import Image  # type: ignore  # noqa: F401
        import pytesseract  # type: ignore

        _ = pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


class FileFormat(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    JSON = "json"
    HTML = "html"
    PDF = "pdf"
    IMAGE = "image"
    AUDIO = "audio"
    ARCHIVE = "archive"
    BINARY = "binary"
    UNKNOWN = "unknown"


_EXT_MAP: dict[str, FileFormat] = {
    ".txt": FileFormat.TEXT,
    ".md": FileFormat.MARKDOWN,
    ".markdown": FileFormat.MARKDOWN,
    ".json": FileFormat.JSON,
    ".html": FileFormat.HTML,
    ".htm": FileFormat.HTML,
    ".pdf": FileFormat.PDF,
    ".png": FileFormat.IMAGE,
    ".jpg": FileFormat.IMAGE,
    ".jpeg": FileFormat.IMAGE,
    ".gif": FileFormat.IMAGE,
    ".webp": FileFormat.IMAGE,
    ".wav": FileFormat.AUDIO,
    ".mp3": FileFormat.AUDIO,
    ".m4a": FileFormat.AUDIO,
    ".ogg": FileFormat.AUDIO,
    ".flac": FileFormat.AUDIO,
    ".webm": FileFormat.AUDIO,
    ".zip": FileFormat.ARCHIVE,
    ".tar": FileFormat.ARCHIVE,
    ".gz": FileFormat.ARCHIVE,
}


def detect_format(filename: str, *, content: bytes | None = None) -> dict[str, Any]:
    """Basic format detection from extension (+ light magic sniff)."""
    path = PurePosixPath(filename)
    ext = path.suffix.lower()
    fmt = _EXT_MAP.get(ext, FileFormat.UNKNOWN)
    mime, _ = mimetypes.guess_type(filename)
    magic_hint = None
    if content:
        if content.startswith(b"%PDF"):
            fmt = FileFormat.PDF
            magic_hint = "pdf"
        elif content.startswith(b"\x89PNG"):
            fmt = FileFormat.IMAGE
            magic_hint = "png"
        elif content.startswith(b"RIFF") and b"WAVE" in content[:16]:
            fmt = FileFormat.AUDIO
            magic_hint = "wav"
        elif content.startswith(b"ID3") or content[:2] == b"\xff\xfb":
            fmt = FileFormat.AUDIO
            magic_hint = "mp3"
        elif content.startswith(b"PK\x03\x04"):
            fmt = FileFormat.ARCHIVE
            magic_hint = "zip"
        elif content[:1] in (b"{", b"[") and fmt is FileFormat.UNKNOWN:
            fmt = FileFormat.JSON
            magic_hint = "json-like"
    return {
        "filename": path.name,
        "extension": ext,
        "format": fmt.value,
        "mime": mime or "application/octet-stream",
        "magic_hint": magic_hint,
        "ocr_available": _ocr_engine_available(),
    }


def parse_content(fmt: FileFormat, content: bytes, *, max_chars: int = 8_000) -> dict[str, Any]:
    """Parse / read supported formats; OCR and rich PDF are stubs."""
    if fmt in (FileFormat.TEXT, FileFormat.MARKDOWN, FileFormat.HTML):
        text = content.decode("utf-8", errors="replace")
        truncated = text[:max_chars]
        return {
            "ok": True,
            "format": fmt.value,
            "text": truncated,
            "truncated": len(text) > max_chars,
            "structure": {"kind": "plain"},
            "ocr": None,
        }
    if fmt is FileFormat.JSON:
        raw = content.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            pretty = json.dumps(data, indent=2, ensure_ascii=False)[:max_chars]
            return {
                "ok": True,
                "format": fmt.value,
                "text": pretty,
                "truncated": len(pretty) >= max_chars,
                "structure": {"kind": "json", "type": type(data).__name__},
                "ocr": None,
            }
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "format": fmt.value,
                "error": f"invalid_json: {exc}",
                "text": raw[:max_chars],
                "truncated": True,
                "structure": {"kind": "json", "valid": False},
                "ocr": None,
            }
    if fmt is FileFormat.PDF:
        # Prefer AttachmentPipeline for exact pypdf / zone status.
        from double_miroir.app.attachments.pipeline import AttachmentPipeline

        return AttachmentPipeline(max_chars=max_chars).process("doc.pdf", content).to_dict()
    if fmt is FileFormat.IMAGE:
        from double_miroir.app.attachments.pipeline import AttachmentPipeline

        return AttachmentPipeline(max_chars=max_chars).process("img.png", content).to_dict()
    if fmt is FileFormat.ARCHIVE:
        return {
            "ok": True,
            "format": fmt.value,
            "text": "",
            "truncated": False,
            "structure": {"kind": "archive", "entries": None, "stub": True},
            "ocr": None,
        }
    return {
        "ok": False,
        "format": fmt.value,
        "error": "unsupported_or_binary",
        "text": "",
        "truncated": False,
        "structure": {"kind": "unknown"},
        "ocr": None,
    }


class FileReadTool:
    """Read tool: detect + parse local/in-memory bytes into untrusted spans.

    Uses the same AttachmentPipeline as the upload path so parse segments
    (path/page/offsets) stay consistent with composer context refs.
    """

    def __init__(self, evidence: EvidenceRegister, *, pipeline: Any | None = None) -> None:
        self.evidence = evidence
        # filename -> bytes (demo / test fixture store)
        self._files: dict[str, bytes] = {}
        # alias (e.g. attachment_id) → canonical filename for format detection
        self._aliases: dict[str, str] = {}
        self._pipeline = pipeline
        self._scope_resolver = None

    def set_scope_resolver(self, resolver: Any) -> None:
        self._scope_resolver = resolver

    def put_fixture(self, filename: str, content: bytes, *, alias: str | None = None) -> None:
        self._files[filename] = content
        if alias:
            self._aliases[str(alias)] = filename
            self._files[str(alias)] = content

    def _pipeline_or_default(self, *, max_chars: int) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        from double_miroir.app.attachments.pipeline import AttachmentPipeline

        return AttachmentPipeline(max_chars=max_chars)

    def detect(self, filename: str) -> dict[str, Any]:
        content = self._files.get(filename)
        result = detect_format(filename, content=content)
        result["untrusted"] = True
        result["tool"] = "files.detect"
        return result

    def read(
        self,
        filename: str = "",
        *,
        attachment_id: str | None = None,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        max_chars: int = 8_000,
    ) -> dict[str, Any]:
        assert_untrusted_payload(
            {"filename": filename, "attachment_id": attachment_id},
            source="files.read",
        )
        key = (attachment_id or "").strip() or (filename or "").strip()
        record = None
        if self._scope_resolver is not None:
            resolved = self._scope_resolver(
                run_id=run_id, profile_id=profile_id, project_id=project_id,
                filename=filename, attachment_id=attachment_id,
            )
            if resolved is None:
                content = None
            else:
                record, content = resolved
                max_chars = max(1, min(int(max_chars), 32_000))
        else:
            # Explicit standalone fixture/demo path, not composed chat.
            content = self._files.get(key) if key else None
            if content is None and filename and attachment_id:
                content = self._files.get(filename)
        if content is None:
            return {
                "ok": False,
                "untrusted": True,
                "tool": "files.read",
                "error": "not_found",
                "filename": filename or key,
                "attachment_id": attachment_id,
            }
        # Resolve a real filename for MIME/format detection (UUID aliases alone are unknown).
        display = record.filename if record is not None else (filename or "").strip()
        if record is not None:
            pass
        elif attachment_id and str(attachment_id) in self._aliases:
            display = self._aliases[str(attachment_id)]
        elif not display or "." not in display:
            for cand, blob in self._files.items():
                if blob is content and cand != key and "." in cand:
                    display = cand
                    break
        filename = display or key
        detection = detect_format(filename, content=content)
        fmt = FileFormat(detection["format"])
        # Prefer the shared attachment pipeline (segments + head/tail).
        pipe = self._pipeline_or_default(max_chars=max_chars)
        try:
            pipe.max_chars = max_chars
        except Exception:
            pass
        result = pipe.process(filename, content)
        text = str(result.text or "")
        parsed = result.to_dict()
        # Fallback for exotic formats if pipeline reports unsupported.
        if not result.ok and fmt in {FileFormat.TEXT, FileFormat.MARKDOWN, FileFormat.HTML, FileFormat.JSON}:
            parsed = parse_content(fmt, content, max_chars=max_chars)
            text = str(parsed.get("text") or "")
        source = Source(
            uri=f"file://{filename}",
            title=filename,
            kind=SourceKind.FILE,
            profile_id=profile_id,
            project_id=project_id,
            untrusted=True,
            metadata={"format": fmt.value, "mime": detection["mime"],
                      **({"attachment_id": str(record.id)} if record is not None else {})},
        )
        # Prefer the tail segment locator when truncated so end citations work.
        segments = list(parsed.get("segments") or [])
        locator = f"file:{filename}:0-{len(text)}"
        span_start, span_end = 0, len(text)
        if segments:
            tail = segments[-1]
            span_start = int(tail.get("start") or 0)
            span_end = int(tail.get("end") or span_start)
            page = tail.get("page")
            path = tail.get("path") or filename
            locator = f"file:{path}"
            if page is not None:
                locator += f":p{page}"
            locator += f":{span_start}-{span_end}"
        span = SourceSpan(
            source_id=source.id,
            start=span_start,
            end=span_end,
            text=text,
            page=(segments[-1].get("page") if segments else None),
            locator=locator,
        )
        entry = None
        if text:
            entry = self.evidence.record(
                source=source,
                span=span,
                run_id=run_id,
                tool_name="files.read",
            )
        return {
            "ok": bool(parsed.get("ok")),
            "untrusted": True,
            "tool": "files.read",
            "filename": filename,
            "detection": detection,
            "parsed": {
                k: v
                for k, v in parsed.items()
                if k != "text"  # text lives on the span / excerpt
            },
            "excerpt": text[:500],
            "segments": segments,
            "source_id": str(source.id),
            "span_id": str(span.id) if text else None,
            "evidence_id": str(entry.id) if entry else None,
            "pipeline": "attachment",
        }

    def as_detect_handler(self) -> Any:
        def handler(payload: dict[str, Any]) -> dict[str, Any]:
            assert_untrusted_payload(payload, source="files.detect")
            return self.detect(str(payload.get("filename", "")))

        return handler

    def as_read_handler(self) -> Any:
        def handler(payload: dict[str, Any]) -> dict[str, Any]:
            assert_untrusted_payload(payload, source="files.read")
            run_raw = payload.get("run_id")
            profile_raw = payload.get("profile_id")
            project_raw = payload.get("project_id")
            return self.read(
                str(payload.get("filename") or ""),
                attachment_id=(
                    str(payload.get("attachment_id"))
                    if payload.get("attachment_id")
                    else None
                ),
                run_id=UUID(str(run_raw)) if run_raw else None,
                profile_id=UUID(str(profile_raw)) if profile_raw else None,
                project_id=UUID(str(project_raw)) if project_raw else None,
                max_chars=int(payload.get("max_chars", 8_000)),
            )

        return handler
