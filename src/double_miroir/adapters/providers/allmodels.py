"""AllModels route identity, independent of transport and persistence."""
from __future__ import annotations

import re
from dataclasses import replace
from double_miroir.domain.errors import DomainError

BASE_URL = "https://api.allmodels.io/oai"
CATALOG_URL = "https://api.allmodels.io/or"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-abliterated"
# The host refuses an unknown reservation tariff. Use a real vendor-enforced
# route price ceiling for budget reservation, not as the actual billed tariff.
MAX_PRICE_USD_PER_MILLION = 10.0
MODEL_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
ROUTE_RE = re.compile(r"[A-Za-z0-9._:/-]+")


def split_model(identity: str) -> tuple[str, str | None]:
    model, sep, route = identity.partition("@")
    if (len(identity) > 512 or not MODEL_RE.fullmatch(model)
            or any(part in {".", ".."} for part in model.split("/"))
            or (sep and (not ROUTE_RE.fullmatch(route) or len(route) > 160 or "::" in route))):
        raise DomainError("AllModels : identifiant auteur/modèle[@fournisseur] invalide.")
    return model, route if sep else None


def routing_body(identity: str) -> dict:
    model, route = split_model(identity)
    preferences = {"max_price": {"prompt": MAX_PRICE_USD_PER_MILLION,
                                 "completion": MAX_PRICE_USD_PER_MILLION}}
    if route:
        preferences.update(only=[route], allow_fallbacks=False)
    return {"model": model, "provider": preferences}


def allmodels_pack(identity: str):
    from double_miroir.adapters.providers.packs import openai_compatible_pack
    split_model(identity)
    pack = openai_compatible_pack(model=identity, provider="allmodels")
    # Conservative host ceiling, not a discovery of actual route capacity.
    caps = replace(pack.capabilities, context_tokens=8192,
                   max_output_tokens=4096, supports_parallel_tool_calls=False,
                   supports_reasoning_effort=False)
    return replace(pack, capabilities=caps,
                   cost_per_1k_tokens_usd=MAX_PRICE_USD_PER_MILLION / 1000)
