"""Extract code blocks into versioned artifacts — keep messages as refs only."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from double_miroir.app.artifacts.manager import ArtifactManager
from double_miroir.domain.entities import ArtifactKind, ArtifactRef

# Fenced code blocks: ```lang?\n...\n```
_FENCE_RE = re.compile(
    r"```([a-zA-Z0-9_+#.\-]*)\n(.*?)```",
    re.DOTALL,
)

# Minimum body size before promoting a fence into a canvas artifact.
_MIN_PROMOTE_CHARS = 40

_LANG_TITLES = {
    "python": "script.py",
    "py": "script.py",
    "javascript": "script.js",
    "js": "script.js",
    "typescript": "script.ts",
    "ts": "script.ts",
    "html": "index.html",
    "css": "styles.css",
    "json": "data.json",
    "sql": "query.sql",
    "bash": "script.sh",
    "sh": "script.sh",
    "markdown": "notes.md",
    "md": "notes.md",
    "go": "main.go",
    "rust": "main.rs",
    "java": "Main.java",
}


@dataclass(frozen=True)
class ExtractedBlock:
    language: str
    content: str
    title: str
    start: int
    end: int


def _title_for(language: str, index: int) -> str:
    lang = (language or "txt").lower().strip()
    base = _LANG_TITLES.get(lang, f"snippet.{lang or 'txt'}")
    if index == 0:
        return base
    stem, _, ext = base.rpartition(".")
    return f"{stem or base}-{index + 1}.{ext or 'txt'}"


def download_filename(title: str, language: str, *, version: int | None = None) -> str:
    """Build a download name that preserves title stem + language extension."""
    raw = (title or "").strip() or "artifact"
    # Drop path separators; keep basename.
    raw = raw.replace("\\", "/").split("/")[-1] or "artifact"
    stem, dot, ext = raw.rpartition(".")
    lang = (language or "").lower().strip()
    lang_ext = ""
    if lang in _LANG_TITLES:
        lang_ext = _LANG_TITLES[lang].rsplit(".", 1)[-1]
    elif lang and lang not in {"text", "txt", "plain"}:
        lang_ext = lang
    if not stem:
        # title had no extension
        stem = raw
        ext = lang_ext or "txt"
    elif lang_ext and ext.lower() in {"txt", "text", "plain"}:
        ext = lang_ext
    elif not ext:
        ext = lang_ext or "txt"
    if version is not None:
        return f"{stem}.v{int(version)}.{ext}"
    return f"{stem}.{ext}"


def extract_fenced_blocks(text: str, *, min_chars: int = _MIN_PROMOTE_CHARS) -> list[ExtractedBlock]:
    """Return substantial fenced code blocks suitable for the code canvas."""
    out: list[ExtractedBlock] = []
    for match in _FENCE_RE.finditer(text or ""):
        lang = (match.group(1) or "").strip()
        body = match.group(2) or ""
        if body.endswith("\n"):
            body = body[:-1]
        if len(body) < min_chars:
            continue
        out.append(
            ExtractedBlock(
                language=lang or "text",
                content=body,
                title=_title_for(lang, len(out)),
                start=match.start(),
                end=match.end(),
            )
        )
    return out


def promote_code_to_artifacts(
    text: str,
    *,
    manager: ArtifactManager,
    profile_id: UUID,
    conversation_id: UUID | None = None,
    project_id: UUID | None = None,
    run_id: UUID | None = None,
    min_chars: int = _MIN_PROMOTE_CHARS,
) -> tuple[str, list[ArtifactRef]]:
    """Lift fenced code into Artifact(kind=CODE); rewrite message with refs.

    The chat thread keeps short placeholders + ``artifact_refs`` — content is
    not duplicated in each message.
    """
    blocks = extract_fenced_blocks(text, min_chars=min_chars)
    if not blocks:
        return text, []

    refs: list[ArtifactRef] = []
    rewritten = text
    for block in reversed(blocks):
        art, ver = manager.create(
            profile_id=profile_id,
            title=block.title,
            content=block.content,
            kind=ArtifactKind.CODE,
            project_id=project_id,
            conversation_id=conversation_id,
            language=block.language,
            summary=f"Extracted from chat ({block.language})",
            created_by_run_id=run_id,
        )
        ref = ArtifactRef(
            artifact_id=art.id,
            version=ver.version,
            title=art.title,
            kind=art.kind.value,
            language=art.language,
        )
        refs.insert(0, ref)
        placeholder = (
            f"\n[artifact:{art.id}|{art.title}|v{ver.version}|{art.language}]\n"
        )
        rewritten = rewritten[: block.start] + placeholder + rewritten[block.end :]

    return rewritten, refs


def preview_payload(
    *,
    content: str,
    language: str,
    title: str,
) -> dict:
    """Build a lightweight preview descriptor for the UI (HTML sandbox when possible)."""
    lang = (language or "").lower()
    can_html = lang in {"html", "htm", "svg"}
    return {
        "title": title,
        "language": language,
        "preview_kind": "html" if can_html else "text",
        "content": content,
        "sandbox": can_html,
    }
