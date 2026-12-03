"""CI helpers — Partie IV §13."""

from __future__ import annotations

import os

import pytest


def require_database_url() -> str:
    """Return DATABASE_URL or skip/fail according to DM_REQUIRE_DATABASE.

    CI postgres job sets DM_REQUIRE_DATABASE=1 so a missing DSN fails the job
    instead of soft-skipping the durable recipes it was meant to run.
    """
    dsn = (os.environ.get("DATABASE_URL") or "").strip()
    if dsn:
        return dsn
    if os.environ.get("DM_REQUIRE_DATABASE") == "1":
        pytest.fail("DATABASE_URL required (DM_REQUIRE_DATABASE=1) — job must not soft-skip")
    pytest.skip("DATABASE_URL required")
