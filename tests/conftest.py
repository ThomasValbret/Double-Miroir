"""Pytest fixtures — demo execution opt-in for harness recipes.

Partie I §5: generated-code stays unavailable without a proven OS backend.
Test recipes that exercise code.exec are explicit demos (DM_EXEC_DEMO).

Partie IV §13: loopback providers A/B need NO_PROXY / cleared HTTP(S)_PROXY
when an inherited corporate proxy would intercept 127.0.0.1. The transport CI
job sets this explicitly; local suites get a soft default for 127.0.0.1.
"""

from __future__ import annotations

import os

# Label the suite as an explicit demo path for reinforced-subprocess recipes.
os.environ.setdefault("DM_EXEC_DEMO", "1")

# Soft default so local A/B loopback is not captured by a host HTTP_PROXY.
_loop = "127.0.0.1,localhost,::1"
if "NO_PROXY" not in os.environ and "no_proxy" not in os.environ:
    os.environ["NO_PROXY"] = _loop
    os.environ["no_proxy"] = _loop

# Keep ASR/TTS deterministic in the suite — live samples opt in via monkeypatch/env.
os.environ.setdefault("DM_ASR_MODE", "preview")
os.environ.setdefault("DM_TTS_MODE", "preview")

# No unsolicited live search during unit tests. Explicit injected transports still work.
os.environ.setdefault("DM_RESEARCH_OFFLINE", "1")


# A CI PostgreSQL service belongs to the whole test job, while DM_DATA_ROOT
# intentionally changes per test. Share a generated test-only encryption key
# across those roots, never replace an operator-supplied key or local DB key.
if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("DATABASE_URL"):
    # Stable across pytest invocations against the same disposable CI DB.
    # This is deliberately not a production secret.
    import base64
    import hashlib
    identity = ":".join(os.environ.get(k, "") for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"))
    os.environ.setdefault("DM_FERNET_KEY", base64.urlsafe_b64encode(
        hashlib.sha256(("double-miroir-ci-fixture:" + identity).encode()).digest()
    ).decode("ascii"))
