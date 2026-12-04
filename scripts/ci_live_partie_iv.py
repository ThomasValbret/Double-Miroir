#!/usr/bin/env python3
"""Partie IV live smokes — envelope ≤ €2 (Quentin).

Exercises post-I–III capabilities with OpenAI/Gemini when keys exist.
Never prints secrets. Emits machine-readable status lines for the preuve.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from uuid import uuid4


BUDGET_USD = float(os.environ.get("DM_LIVE_PARTIE_IV_MAX_USD") or "2")


@dataclass
class Row:
    name: str
    status: str  # executed_ok | executed_fail | skipped
    cost_est_usd: float = 0.0
    detail: str = ""


@dataclass
class Ledger:
    rows: list[Row] = field(default_factory=list)

    @property
    def spent(self) -> float:
        return sum(r.cost_est_usd for r in self.rows if r.status.startswith("executed"))

    def add(self, row: Row) -> None:
        self.rows.append(row)
        print(
            f"live_row name={row.name} status={row.status} "
            f"cost_est_usd={row.cost_est_usd:.4f} detail={row.detail!r}"
        )


def _openai_key() -> str:
    return (os.environ.get("OPENAI_API_KEY") or "").strip()


def _gemini_key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()


def _estimate_chat_cost(prompt_tokens: int, completion_tokens: int, *, model: str) -> float:
    # Public ballpark rates (USD / 1M tokens) — conservative for envelope tracking.
    rates = {
        "gpt-4o-mini": (0.15, 0.60),
        "gpt-4o": (2.50, 10.0),
        "gemini-2.0-flash": (0.10, 0.40),
        "tts-1": (15.0, 0.0),  # per 1M chars ≈ treat chars as tokens proxy
    }
    inp, out = rates.get(model, (1.0, 3.0))
    return (prompt_tokens * inp + completion_tokens * out) / 1_000_000.0


def smoke_openai_text(ledger: Ledger) -> None:
    key = _openai_key()
    if not key:
        ledger.add(Row("openai.text", "skipped", detail="no OPENAI_API_KEY"))
        return
    if ledger.spent >= BUDGET_USD:
        ledger.add(Row("openai.text", "skipped", detail="budget_exhausted"))
        return
    import httpx

    model = os.environ.get("DM_LIVE_OPENAI_MODEL", "gpt-4o-mini")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with one word: pong"}],
        "max_tokens": 8,
        "temperature": 0,
    }
    try:
        with httpx.Client(timeout=45.0) as client:
            r = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            )
        if r.status_code >= 400:
            ledger.add(Row("openai.text", "executed_fail", detail=f"http_{r.status_code}"))
            return
        data = r.json()
        usage = data.get("usage") or {}
        text = (
            ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        ).strip()
        cost = _estimate_chat_cost(
            int(usage.get("prompt_tokens") or 20),
            int(usage.get("completion_tokens") or 2),
            model=model,
        )
        ok = bool(text)
        ledger.add(
            Row(
                "openai.text",
                "executed_ok" if ok else "executed_fail",
                cost_est_usd=cost,
                detail=f"chars={len(text)} tokens={usage.get('total_tokens')}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        ledger.add(Row("openai.text", "executed_fail", detail=type(exc).__name__))


def _solid_png(width: int = 64, height: int = 64, rgb: tuple[int, int, int] = (220, 20, 60)) -> bytes:
    """Minimal valid RGB PNG (OpenAI rejects tiny/corrupt 1×1 fixtures)."""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def smoke_openai_vision(ledger: Ledger) -> None:
    key = _openai_key()
    if not key:
        ledger.add(Row("openai.vision", "skipped", detail="no OPENAI_API_KEY"))
        return
    if ledger.spent + 0.05 > BUDGET_USD:
        ledger.add(Row("openai.vision", "skipped", detail="budget_guard"))
        return
    import base64
    import httpx

    png = _solid_png(64, 64, (220, 20, 60))
    b64 = base64.b64encode(png).decode("ascii")
    model = os.environ.get("DM_LIVE_OPENAI_MODEL", "gpt-4o-mini")
    body = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Dominant color? One English word."},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    },
                ],
            }
        ],
        "max_tokens": 8,
        "temperature": 0,
    }
    try:
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            )
        if r.status_code >= 400:
            ledger.add(Row("openai.vision", "executed_fail", detail=f"http_{r.status_code}"))
            return
        data = r.json()
        usage = data.get("usage") or {}
        text = (
            ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        ).strip()
        cost = _estimate_chat_cost(
            int(usage.get("prompt_tokens") or 1000),
            int(usage.get("completion_tokens") or 2),
            model=model,
        )
        ledger.add(
            Row(
                "openai.vision",
                "executed_ok" if text else "executed_fail",
                cost_est_usd=cost,
                detail=f"reply={text[:40]!r} tokens={usage.get('total_tokens')}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        ledger.add(Row("openai.vision", "executed_fail", detail=type(exc).__name__))


def smoke_openai_tts_asr(ledger: Ledger) -> None:
    key = _openai_key()
    if not key:
        ledger.add(Row("openai.tts_asr", "skipped", detail="no OPENAI_API_KEY"))
        return
    if ledger.spent + 0.08 > BUDGET_USD:
        ledger.add(Row("openai.tts_asr", "skipped", detail="budget_guard"))
        return
    import httpx

    try:
        with httpx.Client(timeout=60.0) as client:
            tts = client.post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": "tts-1",
                    "voice": "alloy",
                    "input": "Bonjour double miroir.",
                    "response_format": "wav",
                },
            )
        if tts.status_code >= 400:
            ledger.add(Row("openai.tts", "executed_fail", detail=f"http_{tts.status_code}"))
            return
        audio = tts.content
        tts_cost = max(0.002, len("Bonjour double miroir.") * 15.0 / 1_000_000.0)
        playable = audio[:4] == b"RIFF"
        ledger.add(
            Row(
                "openai.tts",
                "executed_ok" if playable else "executed_fail",
                cost_est_usd=tts_cost,
                detail=f"bytes={len(audio)} playable={playable}",
            )
        )
        if not playable or ledger.spent + 0.05 > BUDGET_USD:
            ledger.add(Row("openai.asr", "skipped", detail="no_audio_or_budget"))
            return
        with httpx.Client(timeout=60.0) as client:
            asr = client.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                files={"file": ("smoke.wav", audio, "audio/wav")},
                data={"model": "whisper-1"},
            )
        if asr.status_code >= 400:
            ledger.add(Row("openai.asr", "executed_fail", detail=f"http_{asr.status_code}"))
            return
        text = (asr.json().get("text") or "").strip()
        # Whisper ~$0.006 / min ; short clip ≈ $0.01 ceiling
        ledger.add(
            Row(
                "openai.asr",
                "executed_ok" if text else "executed_fail",
                cost_est_usd=0.01,
                detail=f"transcript_chars={len(text)}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        ledger.add(Row("openai.tts_asr", "executed_fail", detail=type(exc).__name__))


def smoke_gemini_text(ledger: Ledger) -> None:
    key = _gemini_key()
    if not key:
        ledger.add(Row("gemini.text", "skipped", detail="no GEMINI/GOOGLE key"))
        return
    if ledger.spent + 0.02 > BUDGET_USD:
        ledger.add(Row("gemini.text", "skipped", detail="budget_guard"))
        return
    import httpx

    # Prefer lite: latest "flash" burns tokens on thoughts and can return empty text.
    model = os.environ.get("DM_LIVE_GEMINI_MODEL", "gemini-flash-lite-latest")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    body = {
        "contents": [{"parts": [{"text": "Reply with one word: pong"}]}],
        "generationConfig": {"maxOutputTokens": 32, "temperature": 0},
    }
    try:
        with httpx.Client(timeout=45.0) as client:
            r = client.post(url, json=body)
        if r.status_code >= 400:
            ledger.add(Row("gemini.text", "executed_fail", detail=f"http_{r.status_code}"))
            return
        data = r.json()
        parts = (
            ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        )
        text = "".join(str(p.get("text") or "") for p in parts).strip()
        meta = data.get("usageMetadata") or {}
        cost = _estimate_chat_cost(
            int(meta.get("promptTokenCount") or 20),
            int(meta.get("candidatesTokenCount") or 2),
            model=model,
        )
        ledger.add(
            Row(
                "gemini.text",
                "executed_ok" if text else "executed_fail",
                cost_est_usd=cost,
                detail=f"chars={len(text)}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        ledger.add(Row("gemini.text", "executed_fail", detail=type(exc).__name__))


def smoke_harness_memory_research(ledger: Ledger) -> None:
    """In-process harness: composed memory path + research.deep tool (no live crawl spend)."""
    if ledger.spent + 0.05 > BUDGET_USD and not _openai_key():
        ledger.add(Row("harness.memory_research", "skipped", detail="budget_guard"))
        return
    try:
        from double_miroir.adapters.providers.gateway import ProviderGateway
        from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
        from double_miroir.app.compose import compose_service
        from double_miroir.app.conversation.intake import IntentRoute
        from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS

        assert "research.deep" in CHAT_SUPPORTED_TOOLS
        intent = IntentRoute(recherche_web=True, conversationnelle=False, urgence_outils="haute")
        assert "research.deep" in intent.announced_tool_names()

        gateway = ProviderGateway(register_http=False)
        gateway.register(MockAlphaProvider())
        # Prefer live openai if key + budget, else mock.
        os.environ.setdefault("DM_ALLOW_PLAIN_PASSWORD", "1")
        svc = compose_service(gateway=gateway)
        email = f"live-piv-{uuid4().hex[:6]}@localhost"
        profile, _ = svc.bootstrap_profile(email=email, display_name="LivePIV")
        conv = svc.create_conversation(profile_id=profile.id)
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="Souviens-toi : mon thème est sombre pour la qualification live.",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))
        extract = sum(1 for r in svc.call_port.records() if r.phase == "extract")
        ledger.add(
            Row(
                "harness.memory_research",
                "executed_ok",
                cost_est_usd=0.0,
                detail=f"extract_calls={extract} research.deep_allowlisted=1",
            )
        )
    except Exception as exc:  # noqa: BLE001
        ledger.add(Row("harness.memory_research", "executed_fail", detail=type(exc).__name__))


def main() -> int:
    print(f"live_partie_iv_budget_usd={BUDGET_USD}")
    print(f"openai_key_present={bool(_openai_key())}")
    print(f"gemini_key_present={bool(_gemini_key())}")
    ledger = Ledger()
    t0 = time.time()
    smoke_harness_memory_research(ledger)
    smoke_openai_text(ledger)
    smoke_gemini_text(ledger)
    smoke_openai_vision(ledger)
    smoke_openai_tts_asr(ledger)
    elapsed = time.time() - t0
    fails = [r for r in ledger.rows if r.status == "executed_fail"]
    oks = [r for r in ledger.rows if r.status == "executed_ok"]
    skips = [r for r in ledger.rows if r.status == "skipped"]
    print(f"live_partie_iv_spent_est_usd={ledger.spent:.4f}")
    print(f"live_partie_iv_elapsed_s={elapsed:.1f}")
    print(f"live_partie_iv_ok={len(oks)} fail={len(fails)} skip={len(skips)}")
    print(f"live_partie_iv_under_budget={ledger.spent <= BUDGET_USD}")
    if fails:
        print("live_partie_iv=FAIL")
        return 1
    print("live_partie_iv=OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
