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
        return ParseResult(
            ok=False,
            format=fmt.value,
            error="unsupported_or_binary",
            structure={"kind": "unknown"},
        )

    def _parse_text(self, fmt: FileFormat, content: bytes) -> ParseResult:
        text = content.decode("utf-8", errors="replace")
        truncated = len(text) > self.max_chars
        return ParseResult(
            ok=True,
            format=fmt.value,
            text=text[: self.max_chars],
            truncated=truncated,
            structure={"kind": "plain", "chars": len(text)},
            references=[{"kind": "text", "chars": min(len(text), self.max_chars)}],
        )

    def _parse_json(self, content: bytes) -> ParseResult:
        raw = content.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            pretty = json.dumps(data, indent=2, ensure_ascii=False)
            truncated = len(pretty) > self.max_chars
            return ParseResult(
                ok=True,
                format=FileFormat.JSON.value,
                text=pretty[: self.max_chars],
                truncated=truncated,
                structure={"kind": "json", "type": type(data).__name__},
                references=[{"kind": "json"}],
            )
        except json.JSONDecodeError as exc:
            return ParseResult(
                ok=False,
                format=FileFormat.JSON.value,
                text=raw[: self.max_chars],
                truncated=True,
                structure={"kind": "json", "valid": False},
                error=f"invalid_json: {exc}",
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
        engine = None
        text = ""
        # Optional Pillow + pytesseract.
        try:
            from PIL import Image  # type: ignore

            img = Image.open(io.BytesIO(content))
            width, height = img.size
            try:
                import pytesseract  # type: ignore

                text = pytesseract.image_to_string(img) or ""
                engine = "pytesseract"
            except Exception:
                engine = "pillow-no-tesseract"
        except Exception:
            engine = None

        zones = []
        if width and height:
            # Quadrant zones for layout provenance even without OCR text.
            hw, hh = width // 2, height // 2
            zones = [
                {"zone_id": "tl", "bbox": [0, 0, hw, hh]},
                {"zone_id": "tr", "bbox": [hw, 0, width, hh]},
                {"zone_id": "bl", "bbox": [0, hh, hw, height]},
                {"zone_id": "br", "bbox": [hw, hh, width, height]},
            ]
        stub = not bool(text)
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
                "stub": stub,
            },
            ocr={
                "status": "ok" if text else "stub",
                "engine": engine or "unavailable",
                "zones": zones,
            },
            references=[{"kind": "image_zone", "zone_id": z["zone_id"]} for z in zones],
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
