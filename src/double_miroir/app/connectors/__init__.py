"""OAuth connectors with minimal scopes, incremental sync, ACL propagation."""

from double_miroir.app.connectors.service import ConnectorService, MINIMAL_SCOPES

__all__ = ["ConnectorService", "MINIMAL_SCOPES"]
