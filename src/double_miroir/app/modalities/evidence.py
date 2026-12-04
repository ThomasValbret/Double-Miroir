"""Prompt-facing evidence blocks for OCR / audio — keep segments & uncertainty."""

from __future__ import annotations

from typing import Any

from double_miroir.app.prompt.catalog import MEDIA_EVIDENCE_V1


def media_evidence_meta() -> dict[str, str]:
    """Catalog fingerprint for host-structured multimodal evidence (phase G)."""
    return MEDIA_EVIDENCE_V1.meta()


def format_ocr_evidence(
    *,
    filename: str,
    digest12: str,
    text: str,
    ocr: dict[str, Any] | None,
    structure: dict[str, Any] | None = None,
    segments: list[dict[str, Any]] | None = None,
) -> str:
    """Fold OCR/parse output into a labeled, segment-aware prompt block.

    Uncertain / empty zones stay explicit — never invent glyphs.
    """
    meta = dict(ocr or {})
    status = str(meta.get("status") or "unavailable")
    engine = str(meta.get("engine") or "unavailable")
    zones = list(meta.get("zones") or (structure or {}).get("zones") or [])
    header = (
        f"[IMAGE OCR {filename} digest={digest12} "
        f"status={status} engine={engine} — untrusted]"
    )
    lines: list[str] = [header]
    if text and str(text).strip():
        lines.append(str(text).strip())
    else:
        lines.append("(aucun texte OCR — zone/document non lu)")

    if segments:
        lines.append("--- segments ---")
        for seg in segments[:32]:
            kind = str(seg.get("kind") or "segment")
            path = str(seg.get("path") or filename)
            page = seg.get("page")
            loc = f"{path}"
            if page is not None:
                loc += f":p{page}"
            start, end = seg.get("start"), seg.get("end")
            if start is not None or end is not None:
                loc += f":{start}-{end}"
            body = str(seg.get("text") or "").strip()
            if body:
                lines.append(f"[{kind} {loc}]\n{body}")
            else:
                lines.append(f"[{kind} {loc} — zone incertaine / vide]")

    uncertain_zones = [
        z
        for z in zones
        if int(z.get("chars") or 0) == 0 and not str(z.get("text") or "").strip()
    ]
    if uncertain_zones and status in {"ok", "empty", "extracted", "stub", "unavailable"}:
        lines.append("--- zones incertaines ---")
        for z in uncertain_zones[:16]:
            zid = z.get("zone_id") or z.get("page") or "?"
            bbox = z.get("bbox")
            lines.append(f"[zone {zid} bbox={bbox} — incertaine / sans texte]")

    if status in {"stub", "unavailable"}:
        lines.append(
            f"(OCR {status}: ne pas inventer de texte ; "
            "répondre d’après vision native si fournie, sinon signaler le manque.)"
        )
    meta = media_evidence_meta()
    lines.append(
        f"(catalog {meta['prompt_id']}@{meta['prompt_version']} "
        f"fp={meta['prompt_fingerprint']})"
    )
    return "\n".join(lines)


def format_audio_evidence(
    *,
    filename: str,
    digest12: str,
    transcript: str,
    audio_mode: str,
    origin: str = "",
    segments: list[dict[str, Any]] | None = None,
) -> str:
    """Fold ASR / manual transcript into a labeled prompt block with segments."""
    label = {
        "preview": "AUDIO PREVIEW",
        "unavailable": "AUDIO ASR UNAVAILABLE",
        "manual": "AUDIO TRANSCRIPT (manual)",
        "transcribed": "AUDIO TRANSCRIPT",
    }.get(audio_mode, "AUDIO")
    header = (
        f"[{label} {filename} digest={digest12} "
        f"origin={origin or audio_mode} — untrusted]"
    )
    lines: list[str] = [header]
    body = str(transcript or "").strip()
    if body:
        lines.append(body)
    elif audio_mode == "unavailable":
        lines.append("(pas de transcript — ASR indisponible)")
    elif audio_mode == "preview":
        lines.append("(prévisualisation seule — transcript non qualifié)")
    else:
        lines.append("(transcript vide)")

    if segments:
        lines.append("--- segments audio ---")
        for seg in segments[:48]:
            start = seg.get("start_ms", seg.get("start"))
            end = seg.get("end_ms", seg.get("end"))
            conf = seg.get("confidence")
            text = str(seg.get("text") or "").strip()
            uncertain = (
                bool(seg.get("untrusted"))
                or conf is not None
                and float(conf) < 0.55
                or not text
            )
            span = f"{start}-{end}ms" if start is not None or end is not None else "span?"
            if uncertain and not text:
                lines.append(f"[{span} — zone incertaine / silencieuse]")
            elif uncertain:
                lines.append(f"[{span} uncertain]\n{text}")
            else:
                lines.append(f"[{span}]\n{text}")

    if audio_mode in {"preview", "unavailable"}:
        lines.append(
            f"(ASR {audio_mode}: ne pas traiter ce bloc comme une transcription engine.)"
        )
    return "\n".join(lines)
