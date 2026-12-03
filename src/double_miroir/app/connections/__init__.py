"""Optional provider connections (Lot 2) — secrets stay server-side."""

from double_miroir.app.connections.service import (
    ConnectionService,
    ProviderConnection,
    SecretBox,
    effective_capabilities,
)

__all__ = [
    "ConnectionService",
    "ProviderConnection",
    "SecretBox",
    "effective_capabilities",
]
