"""OAuth connectors with minimal scopes, incremental sync, ACL propagation.

Lot 3 also exposes a real local-folder connector and optional Notion/Drive readers.
"""

from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.connectors.service import ConnectorService, MINIMAL_SCOPES

__all__ = [
    "ConnectorService",
    "MINIMAL_SCOPES",
    "LocalFolderConnector",
    "RemoteConnectorHub",
]
