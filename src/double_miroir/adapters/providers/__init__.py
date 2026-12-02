"""Provider adapters and gateway. Domain must not import this package."""

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
    ToolCallDelta,
)
from double_miroir.adapters.providers.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.adapters.providers.mock_gamma import MockGammaProvider
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import REQUIRED_LIVE_PROVIDERS
from double_miroir.adapters.providers.registry import (
    register_http_providers,
    required_provider_report,
)

__all__ = [
    "CompatibilityPack",
    "CompletionRequest",
    "CompletionResult",
    "MockAlphaProvider",
    "MockBetaProvider",
    "MockGammaProvider",
    "OpenAICompatibleProvider",
    "ProviderAuthError",
    "ProviderCapabilities",
    "ProviderError",
    "ProviderGateway",
    "ProviderRateLimitError",
    "ProviderTimeoutError",
    "REQUIRED_LIVE_PROVIDERS",
    "StreamChunk",
    "ToolCallDelta",
    "register_http_providers",
    "required_provider_report",
]
