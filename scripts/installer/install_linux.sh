#!/usr/bin/env bash
# Source launcher. Prefer the packaged native executable when available.
set -euo pipefail
cd "$(dirname "$0")/../.."
exec python3 scripts/installer/manager.py "$@"
