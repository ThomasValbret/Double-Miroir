#!/usr/bin/env bash
# Source launcher. Prefer the packaged native executable when available.
set -euo pipefail
cd "$(dirname "$0")/../.."
exec "${PYTHON:-python3.12}" scripts/installer/manager.py "$@"
