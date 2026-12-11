"""Ollama hosted service, separate from the local Ollama transport."""
from dataclasses import replace
from double_miroir.adapters.providers.packs import ollama_pack

BASE_URL = "https://ollama.com/v1"
# Public peak USD / million tokens, checked 2026-12-09.
# https://ollama.com/pricing . Not a billing receipt or account entitlement.
# Only known aliases are admitted to a metered run; unpriced models fail closed.
RATES = {
    "beam": (0.125, 0.40), "deepseek-v4.1-flash": (0.30, 1.20),
    "deepseek-v4-pro": (1.32, 3.96), "ergo": (1.10, 3.30),
    "gemma4": (0.14, 0.40), "gemma4:31b": (0.14, 0.40),
    "glm-5.4": (1.40, 4.40), "glm-5.3": (1.40, 4.40),
    "glm-5.3-flash": (0.15, 0.50), "glm-5.2": (1.40, 4.40),
    "gpt-oss:120b": (0.15, 0.60), "gpt-oss:20b": (0.07, 0.30),
    "hy4": (0.834, 2.501), "inkling-2-small": (0.30, 1.00),
}


def rates(model):
    return RATES.get(model.removesuffix(":cloud").removesuffix("-cloud"))


def cloud_pack(model):
    pack = ollama_pack(model=model)
    price = rates(model)
    return replace(pack, provider="ollama-cloud", data_residency="any",
        prompt_adaptation="Ollama Cloud via OpenAI-compatible Chat Completions. "
                          "Use tools only as supported; do not assume local execution.",
        # Official OpenAI compatibility docs list stream_options.include_usage.
        # Unknown usage remains unknown if the cloud omits the final receipt.
        capabilities=replace(pack.capabilities, structured_json=False, supports_stream_options=True),
        cost_per_1k_tokens_usd=max(price)/1000 if price else 0.0,
        available=price is not None)
