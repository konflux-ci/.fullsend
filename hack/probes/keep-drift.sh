#!/usr/bin/env bash
# Apply one repository's shim-policy declaration after install.
#
#   ./keep-drift.sh <manifest> <owner/repo> <checkout-of-the-install-branch>
#
# Thin wrapper over hack/keep_drift.py; exit 0 nothing to deliver, 1 differences
# remain (the files it changed are printed), 2 could not map the declaration.
set -euo pipefail
exec python3 "$(dirname "$0")/../keep_drift.py" "$@"
