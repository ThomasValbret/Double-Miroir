"""Ollama local adapter — dedicated pack (prompt + ollama-tools dialect).

Wire format is OpenAI-compatible (/v1); the pack (not a generic compat default)
carries Ollama-specific prompt adaptation, local residency, and tool dialect.
Selecting ``ollama`` auto-applies this pack on the single ReAct harness.
"""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import ollama_pack


def from_env() -> OpenAICompatibleProvider | None:
    """Register when OLLAMA_ENABLED=1 or an explicit OLLAMA_BASE_URL is set.

    Opt-in so CI stays mock-only unless the operator enables local Ollama.
    """
    enabled = (os.environ.get("OLLAMA_ENABLED") or "").strip().lower() in {"1", "true", "yes"}
    base_url = (os.environ.get("OLLAMA_BASE_URL") or "").strip()
    if not enabled and not base_url:
        return None
    if not base_url:
        base_url = "http://127.0.0.1:11434/v1"
    model = (os.environ.get("OLLAMA_MODEL") or "llama3.2").strip()
    api_key = (os.environ.get("OLLAMA_API_KEY") or "ollama").strip()
    return OpenAICompatibleProvider(
        pack=ollama_pack(model=model),
        base_url=base_url,
        api_key=api_key,
    )
