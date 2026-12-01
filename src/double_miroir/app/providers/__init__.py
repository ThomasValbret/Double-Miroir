"""Provider routing and failover (policy-owned; domain stays provider-free)."""

from double_miroir.app.providers.failover import FailoverResult, ProviderFailover
from double_miroir.app.providers.router import ProviderRouter, RoutingDecision

__all__ = [
    "FailoverResult",
    "ProviderFailover",
    "ProviderRouter",
    "RoutingDecision",
]
