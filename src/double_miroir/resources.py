"""Runtime resources from a wheel or the exact development source tree.

Never resolve migrations or UI assets from the working directory.
"""
from pathlib import Path, PureWindowsPath

PACKAGE = Path(__file__).resolve().parent


def resource_path(relative: str) -> Path:
    path = Path(relative)
    if path.anchor or PureWindowsPath(relative).anchor or "\\" in relative or ".." in path.parts:
        raise ValueError("Invalid resource path")
    embedded = PACKAGE / "_resources" / path
    if embedded.exists():
        return embedded
    # Editable install: only the source checkout containing this module.
    if PACKAGE.parent.name == "src":
        root = PACKAGE.parent.parent
        if (root / "pyproject.toml").is_file():
            return root / path
    return embedded
