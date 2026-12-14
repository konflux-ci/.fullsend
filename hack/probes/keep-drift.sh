#!/usr/bin/env bash
# Apply one repository's shim-policy declaration after install.
#
#   ./keep-drift.sh <manifest> <owner/repo> <checkout-of-the-install-branch>
#
# Thin wrapper over hack/keep_drift.py; exit 0 when a verdict is reached (the
# decision line says close or leave-open), 2 when it cannot map the declaration.
set -euo pipefail
exec python3 "$(dirname "$0")/../keep_drift.py" "$@"
