"""Run the actual shipped JavaScript navigation tests when Node is installed."""
from pathlib import Path
import shutil
import subprocess
import pytest


def test_ux1_navigation_controller():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for SPA JavaScript tests")
    root = Path(__file__).resolve().parents[1]
    subprocess.run([node, "--test", str(root / "tests" / "ux1_navigation.test.cjs")],
                   cwd=root, check=True, timeout=30)
