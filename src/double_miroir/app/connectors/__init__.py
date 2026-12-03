"""OAuth connectors with minimal scopes, incremental sync, ACL propagation.

Lot 3 / étape 11: dossier local serveur, URL projet révisée, Notion/Drive readers.
"""

from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.project_url import ProjectUrlCaptureService
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.connectors.service import ConnectorService, MINIMAL_SCOPES

__all__ = [
    "ConnectorService",
    "MINIMAL_SCOPES",
    "LocalFolderConnector",
    "RemoteConnectorHub",
    "ProjectUrlCaptureService",
]
