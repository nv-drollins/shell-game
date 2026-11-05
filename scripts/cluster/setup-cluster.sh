#!/usr/bin/env bash
# Read-only verification by default. See --help for staged, admin-run setup.
# Never distributes keys, changes host trust, or applies networking over SSH.
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/detect_and_configure_cluster_networking.py" --cluster "$@"
