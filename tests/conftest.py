"""Pytest fixtures — demo execution opt-in for harness recipes.

Partie I §5: generated-code stays unavailable without a proven OS backend.
Test recipes that exercise code.exec are explicit demos (DM_EXEC_DEMO).
"""

from __future__ import annotations

import os

# Label the suite as an explicit demo path for reinforced-subprocess recipes.
os.environ.setdefault("DM_EXEC_DEMO", "1")
