"""Normalized provider errors — adapters map vendor failures here."""

from __future__ import annotations


class ProviderError(Exception):
    """Base adapter failure (network, auth, rate limit, protocol)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status_code: int | None = None,
        retryable: bool = False,
        code: str = "",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable
        self.code = code


class ProviderAuthError(ProviderError):
    def __init__(self, message: str, *, provider: str = "", status_code: int | None = 401) -> None:
        super().__init__(
            message, provider=provider, status_code=status_code, retryable=False, code="auth"
        )


class ProviderRateLimitError(ProviderError):
    def __init__(self, message: str, *, provider: str = "", status_code: int | None = 429) -> None:
        super().__init__(
            message, provider=provider, status_code=status_code, retryable=True, code="rate_limit"
        )


class ProviderTimeoutError(ProviderError):
    def __init__(self, message: str, *, provider: str = "") -> None:
        super().__init__(
            message, provider=provider, status_code=None, retryable=True, code="timeout"
        )


def map_http_error(provider: str, status_code: int, body: str) -> ProviderError:
    """Map HTTP status to a normalized error."""
    snippet = (body or "").strip()[:300]
    if status_code in {401, 403}:
        return ProviderAuthError(
            f"{provider} auth failed ({status_code}): {snippet}",
            provider=provider,
            status_code=status_code,
        )
    if status_code == 429:
        return ProviderRateLimitError(
            f"{provider} rate limited: {snippet}",
            provider=provider,
            status_code=status_code,
        )
    retryable = status_code >= 500
    return ProviderError(
        f"{provider} HTTP {status_code}: {snippet}",
        provider=provider,
        status_code=status_code,
        retryable=retryable,
        code="http",
    )
