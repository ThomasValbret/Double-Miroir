"""Git task workflow with policy gates."""

from double_miroir.app.git.hooks import hooks_execution_plan, instruction_files_are_not_permissions
from double_miroir.app.git.secrets import scan_files, scan_text
from double_miroir.app.git.service import GitTaskService, PROTECTED_BRANCHES

__all__ = [
    "PROTECTED_BRANCHES",
    "GitTaskService",
    "hooks_execution_plan",
    "instruction_files_are_not_permissions",
    "scan_files",
    "scan_text",
]
