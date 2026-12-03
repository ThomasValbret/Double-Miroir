"""Deterministic attachment parsing — runs BEFORE any LLM call.

Supports: plain text / markdown / json / html, ZIP list+safe extract,
PDF/image OCR with pages/zones when optional deps exist; otherwise structural stubs.
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from double_miroir.app.tools.files import FileFormat, detect_format


def clip_head_tail(text: str, max_chars: int) -> tuple[str, bool]:
    """Keep head and tail so end-of-document passages remain citable."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    marker = "\n…[truncated middle]…\n"
    room = max_chars - len(marker)
    if room < 2:
        return text[:max_chars], True
    head = room // 2
    tail = room - head
    return text[:head] + marker + text[-tail:], True


@dataclass
class ParseResult:
    ok: bool
    format: str
    text: str = ""
    truncated: bool = False
    structure: dict[str, Any] = field(default_factory=dict)
    ocr: dict[str, Any] | None = None
    untrusted: bool = True
    error: str | None = None
    references: list[dict[str, Any]] = field(default_factory=list)
    segments: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "format": self.format,
            "text": self.text,
            "truncated": self.truncated,
            "structure": self.structure,
            "ocr": self.ocr,
            "untrusted": self.untrusted,
            "error": self.error,
            "references": self.references,
            "segments": self.segments,
        }


class AttachmentPipeline:
    """Fully deterministic parse path — no provider / LLM calls."""

    def __init__(self, *, max_chars: int = 24_000, max_zip_members: int = 64) -> None:
        self.max_chars = max_chars
        self.max_zip_members = max_zip_members

    def process(self, filename: str, content: bytes) -> ParseResult:
        meta = detect_format(filename, content=content)
        fmt = FileFormat(meta["format"])
        if fmt in {FileFormat.TEXT, FileFormat.MARKDOWN, FileFormat.HTML}:
            return self._parse_text(fmt, content)
        if fmt is FileFormat.JSON:
            return self._parse_json(content)
        if fmt is FileFormat.ARCHIVE:
            return self._parse_zip(filename, content)
        if fmt is FileFormat.PDF:
            return self._parse_pdf(content)
        if fmt is FileFormat.IMAGE:
            return self._parse_image(filename, content)
        if fmt is FileFormat.AUDIO:
            return self._parse_audio(filename, content)
        return ParseResult(
            ok=False,
            format=fmt.value,
            error="unsupported_or_binary",
            structure={"kind": "unknown"},
        )

    def _segments_for_text(
        self, *, path: str, text: str, page: int | None = None
    ) -> list[dict[str, Any]]:
        clipped, truncated = clip_head_tail(text, self.max_chars)
        segs: list[dict[str, Any]] = [
            {
                "path": path,
                "page": page,
                "start": 0,
                "end": min(len(text), max(len(clipped) // 2, 1) if truncated else len(text)),
                "kind": "head",
                "text": clipped if not truncated else clipped.split("\n…[truncated middle]…\n", 1)[0],
            }
        ]
        if truncated and "\n…[truncated middle]…\n" in clipped:
            tail = clipped.split("\n…[truncated middle]…\n", 1)[1]
            segs.append(
                {
                    "path": path,
                    "page": page,
                    "start": max(0, len(text) - len(tail)),
                    "end": len(text),
                    "kind": "tail",
                    "text": tail,
                }
            )
        return segs

    def _parse_text(self, fmt: FileFormat, content: bytes) -> ParseResult:
        text = content.decode("utf-8", errors="replace")
        clipped, truncated = clip_head_tail(text, self.max_chars)
        path = f"text/{fmt.value}"
        return ParseResult(
            ok=True,
            format=fmt.value,
            text=clipped,
            truncated=truncated,
            structure={"kind": "plain", "chars": len(text), "kept_chars": len(clipped)},
            references=[
                {
                    "kind": "text",
                    "chars": len(clipped),
                    "source_chars": len(text),
                    "truncated": truncated,
                }
            ],
            segments=self._segments_for_text(path=path, text=text),
        )

    def _parse_json(self, content: bytes) -> ParseResult:
        raw = content.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            pretty = json.dumps(data, indent=2, ensure_ascii=False)
            clipped, truncated = clip_head_tail(pretty, self.max_chars)
            return ParseResult(
                ok=True,
                format=FileFormat.JSON.value,
                text=clipped,
                truncated=truncated,
                structure={"kind": "json", "type": type(data).__name__, "chars": len(pretty)},
                references=[{"kind": "json", "truncated": truncated}],
                segments=self._segments_for_text(path="json", text=pretty),
            )
        except json.JSONDecodeError as exc:
            clipped, _ = clip_head_tail(raw, self.max_chars)
            return ParseResult(
                ok=False,
                format=FileFormat.JSON.value,
                text=clipped,
                truncated=True,
                structure={"kind": "json", "valid": False},
                error=f"invalid_json: {exc}",
                segments=self._segments_for_text(path="json", text=raw),
            )

    def _parse_zip(self, filename: str, content: bytes) -> ParseResult:
        """List + safe extract (no path traversal, no absolute paths, size caps)."""
        entries: list[dict[str, Any]] = []
        extracted_texts: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()[: self.max_zip_members]
                for info in infos:
                    name = info.filename
                    safe = self._safe_zip_name(name)
                    entry = {
                        "name": name,
                        "safe_name": safe,
                        "size": info.file_size,
                        "compressed_size": info.compress_size,
                        "is_dir": name.endswith("/"),
                        "extracted": False,
                        "rejected": safe is None,
                    }
                    if safe and not entry["is_dir"] and info.file_size <= 2_000_000:
                        raw = zf.read(info)
                        # Nested parse for text-like members only (deterministic).
                        child = detect_format(safe, content=raw)
                        child_fmt = FileFormat(child["format"])
                        if child_fmt in {
                            FileFormat.TEXT,
                            FileFormat.MARKDOWN,
                            FileFormat.JSON,
                            FileFormat.HTML,
                        }:
                            child_res = self.process(safe, raw)
                            entry["extracted"] = True
                            entry["child_format"] = child_fmt.value
                            if child_res.text:
                                extracted_texts.append(
                                    f"--- {safe} ---\n{child_res.text[:4_000]}"
                                )
                    entries.append(entry)
        except zipfile.BadZipFile as exc:
            return ParseResult(
                ok=False,
                format=FileFormat.ARCHIVE.value,
                error=f"bad_zip: {exc}",
                structure={"kind": "archive", "entries": []},
            )
        text = "\n\n".join(extracted_texts)[: self.max_chars]
        return ParseResult(
            ok=True,
            format=FileFormat.ARCHIVE.value,
            text=text,
            truncated=len(text) >= self.max_chars,
            structure={
                "kind": "archive",
                "filename": PurePosixPath(filename).name,
                "entries": entries,
                "stub": False,
            },
            references=[
                {"kind": "zip_entry", "name": e["safe_name"] or e["name"]}
                for e in entries
                if not e["is_dir"]
            ],
        )

    def _parse_pdf(self, content: bytes) -> ParseResult:
        # Prefer pypdf when installed; else structural page/zone stub (still deterministic).
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(content))
            pages: list[dict[str, Any]] = []
            texts: list[str] = []
            for i, page in enumerate(reader.pages):
                page_text = page.extract_text() or ""
                zone = {
                    "page": i + 1,
                    "zone_id": f"p{i+1}-full",
                    "bbox": [0, 0, float(page.mediabox.width), float(page.mediabox.height)],
                    "chars": len(page_text),
                }
                pages.append({"page": i + 1, "zones": [zone], "text": page_text[:8_000]})
                if page_text.strip():
                    texts.append(f"[page {i+1}]\n{page_text}")
            joined = "\n\n".join(texts)
            return ParseResult(
                ok=True,
                format=FileFormat.PDF.value,
                text=joined[: self.max_chars],
                truncated=len(joined) > self.max_chars,
                structure={"kind": "pdf", "pages": pages, "stub": False},
                ocr={
                    "status": "extracted",
                    "engine": "pypdf",
                    "page_count": len(pages),
                },
                references=[{"kind": "pdf_page", "page": p["page"]} for p in pages],
            )
        except Exception:
            # Deterministic structural placeholder with page/zone schema.
            size = len(content)
            approx_pages = max(1, size // 50_000)
            pages = [
                {
                    "page": i + 1,
                    "zones": [
                        {
                            "page": i + 1,
                            "zone_id": f"p{i+1}-full",
                            "bbox": [0, 0, 612, 792],
                            "chars": 0,
                        }
                    ],
                    "text": "",
                }
                for i in range(min(approx_pages, 20))
            ]
            return ParseResult(
                ok=True,
                format=FileFormat.PDF.value,
                text="",
                structure={"kind": "pdf", "pages": pages, "stub": True},
                ocr={
                    "status": "stub",
                    "message": "Install pypdf for text extraction; OCR zones reserved",
                    "page_count": len(pages),
                },
                references=[{"kind": "pdf_page", "page": p["page"]} for p in pages],
            )

    def _parse_image(self, filename: str, content: bytes) -> ParseResult:
        width = height = None
        engine = "unavailable"
        text = ""
        status = "unavailable"
        # Optional Pillow + pytesseract — exact status, never silent stub-as-ok.
        try:
            from PIL import Image  # type: ignore

            img = Image.open(io.BytesIO(content))
            width, height = img.size
            try:
                import pytesseract  # type: ignore

                text = (pytesseract.image_to_string(img) or "").strip()
                engine = "pytesseract"
                status = "ok" if text else "empty"
            except Exception as exc:
                engine = "pillow-no-tesseract"
                status = "unavailable"
                # Keep message for operators; do not invent glyphs.
                _ = str(exc)
        except Exception:
            engine = "unavailable"
            status = "unavailable"

        zones: list[dict[str, Any]] = []
        if width and height:
            # Quadrant zones for layout provenance even without OCR text.
            hw, hh = width // 2, height // 2
            zones = [
                {"zone_id": "tl", "bbox": [0, 0, hw, hh], "chars": 0},
                {"zone_id": "tr", "bbox": [hw, 0, width, hh], "chars": 0},
                {"zone_id": "bl", "bbox": [0, hh, hw, height], "chars": 0},
                {"zone_id": "br", "bbox": [hw, hh, width, height], "chars": 0},
            ]
            if text and status == "ok":
                # Single full-frame zone when engine returned text (no layout map).
                zones = [
                    {
                        "zone_id": "full",
                        "bbox": [0, 0, width, height],
                        "chars": len(text),
                        "text": text[:2_000],
                    }
                ]
        return ParseResult(
            ok=True,
            format=FileFormat.IMAGE.value,
            text=text[: self.max_chars],
            truncated=len(text) > self.max_chars,
            structure={
                "kind": "image",
                "filename": PurePosixPath(filename).name,
                "width": width,
                "height": height,
                "zones": zones,
                "stub": status != "ok",
            },
            ocr={
                "status": status,
                "engine": engine,
                "zones": zones,
                "message": (
                    None
                    if status == "ok"
                    else (
                        "Install pillow+pytesseract (+ tesseract binary) for image OCR"
                        if status == "unavailable"
                        else "OCR engine returned no text"
                    )
                ),
            },
            references=[{"kind": "image_zone", "zone_id": z["zone_id"]} for z in zones],
        )

    def _parse_audio(self, filename: str, content: bytes) -> ParseResult:
        """Recorded audio — bytes kept; transcript filled later (ASR / edit)."""
        digest = __import__("hashlib").sha256(content).hexdigest()[:16]
        return ParseResult(
            ok=True,
            format=FileFormat.AUDIO.value,
            text="",
            structure={
                "kind": "audio",
                "filename": PurePosixPath(filename).name,
                "byte_size": len(content),
                "digest": digest,
                "stub": True,
            },
            ocr=None,
            references=[{"kind": "audio", "digest": digest}],
            segments=[],
        )

    @staticmethod
    def _safe_zip_name(name: str) -> str | None:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts:
            return None
        if name.startswith("/") or name.startswith("\\"):
            return None
        cleaned = "/".join(p for p in path.parts if p not in {"", "."})
        return cleaned or None
