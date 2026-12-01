"""Provider adapters and gateway. Domain must not import this package."""

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    ProviderCapabilities,
    StreamChunk,
)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider

__all__ = [
    "CompatibilityPack",
    "MockAlphaProvider",
    "MockBetaProvider",
    "ProviderCapabilities",
    "ProviderGateway",
    "StreamChunk",
]
