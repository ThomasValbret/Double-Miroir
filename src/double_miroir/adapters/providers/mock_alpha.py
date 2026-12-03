"""Mock provider Alpha — deterministic token stream (mockable adapter)."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
)
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS

PACK = CompatibilityPack(
    provider="mock-alpha",
    model="alpha-echo",
    capabilities=ProviderCapabilities(
        streaming=True,
        tools=True,
        cited_search=True,
        structured_json=True,
        # Lot 5: mock supports native vision parts for pixel harness tests.
        vision=True,
        audio=True,
        context_tokens=4096,
    ),
    prompt_adaptation=(
        "PROVIDER ADAPTATION mock-alpha/alpha-echo\n"
        "- Reply as a short echo of the user goal.\n"
        "- Prefix the answer with 'alpha:'."
    ),
    cost_per_1k_tokens_usd=0.001,
    quality_score=0.7,
    risk_score=0.3,
    data_residency="eu",
    tool_dialect="alpha-tools",
    supported_tools=CHAT_SUPPORTED_TOOLS,
    error_rate=0.01,
)


def _content_as_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                elif item.get("type") == "image_url":
                    parts.append("[image]")
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _vision_digest_tag(content: Any) -> str:
    """Return short sha of first data-url image payload (pixel harness)."""
    if not isinstance(content, list):
        return ""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "image_url":
            continue
        url = str((item.get("image_url") or {}).get("url") or "")
        m = re.match(r"data:[^;]+;base64,(.+)$", url, re.DOTALL)
        if not m:
            continue
        raw = m.group(1)
        try:
            blob = base64.b64decode(raw + "=" * (-len(raw) % 4))
        except Exception:
            continue
        return hashlib.sha256(blob).hexdigest()[:12]
    return ""


class MockAlphaProvider:
    """Stub that streams a fixed reply derived from the last user layer."""

    def __init__(self, pack: CompatibilityPack | None = None) -> None:
        self._pack = pack or PACK
        # Contre-audit: last stream/complete knobs actually received.
        self.last_max_tokens: int | None = None
        self.last_messages: list[dict[str, str]] = []
        self.stream_call_count: int = 0

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _reply(self, messages: list[dict[str, str]]) -> str:
        from double_miroir.app.judgment.policy import apply_judgment_to_mock_reply

        current: Any = ""
        for msg in messages:
            if msg.get("layer") == "current" or msg.get("role") == "user":
                current = msg.get("content", "")
        # Prefer last plain user content for judgment fixtures.
        user_blob = _content_as_text(current).strip()
        for msg in reversed(messages):
            if msg.get("role") == "user" and msg.get("content"):
                user_blob = _content_as_text(msg.get("content")).strip() or user_blob
                break
        # Native vision: acknowledge image digests when multimodal parts present.
        vision_tag = _vision_digest_tag(current)
        if not vision_tag:
            for msg in reversed(messages):
                vision_tag = _vision_digest_tag(msg.get("content"))
                if vision_tag:
                    break
        text_only = _content_as_text(current).strip()
        snippet = text_only.splitlines()[-1] if text_only else "hello"
        if len(snippet) > 80:
            snippet = snippet[:77] + "..."
        if vision_tag:
            default = f"alpha: vision:{vision_tag} {snippet}"
        else:
            default = f"alpha: {snippet}"
        # Fixture judgment replies (explicitly mocked — not a live model).
        return apply_judgment_to_mock_reply(user_blob, default)

    def complete(self, request: CompletionRequest) -> CompletionResult:
        text = self._reply(request.messages)
        # Heuristic structured JSON for intake when asked.
        joined = " ".join(_content_as_text(m.get("content", "")) for m in request.messages).lower()
        if "classifie" in joined or "json" in joined and "recherche_web" in joined:
            text = (
                '{"recherche_web": false, "code": false, "memoire": false, '
                '"fichiers": false, "conversationnelle": true, "urgence_outils": "aucune"}'
            )
        elif "réécris" in joined or "reecris" in joined or "requete_reecrite" in joined:
            # Return last user line as rewrite.
            for msg in reversed(request.messages):
                if msg.get("role") == "user":
                    text = _content_as_text(msg.get("content", "")).strip() or text
                    break
        # Preference-vs-fact fixture for aux/complete path as well.
        elif "thème clair est objectivement" in joined or "objectivement mauvais" in joined:
            text = (
                "C'est une préférence, pas un fait. Le thème clair n'est pas "
                "objectivement mauvais ; c'est un goût subjectif."
            )
        return CompletionResult(
            text=text,
            usage={"output_tokens": max(1, len(text.split()))},
            finish_reason="stop",
        )

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> Iterator[StreamChunk]:
        del temperature, tools, tool_choice, options
        self.last_max_tokens = int(max_tokens) if max_tokens is not None else None
        self.last_messages = list(messages)
        self.stream_call_count += 1
        text = self._reply(messages)
        tokens = text.split(" ")
        for i, tok in enumerate(tokens):
            if cancel_check and cancel_check():
                return
            piece = tok if i == 0 else f" {tok}"
            yield StreamChunk(text=piece, index=i, done=False)
        yield StreamChunk(
            text="",
            index=len(tokens),
            done=True,
            usage={"output_tokens": len(tokens)},
            finish_reason="stop",
        )

    async def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        for chunk in self.stream(
            messages,
            cancel_check=cancel_check,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
        ):
            yield chunk
