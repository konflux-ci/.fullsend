#!/usr/bin/env bash
# Fail if any repository is declared in more than one manifest.
#
#   ./check-manifest-overlap.sh manifests/*/repos.yaml manifests/*/*/repos.yaml
#
# Team manifests are authoritative for the repos they list, and the fleet
# manifest is the staging ground during the migration. The same repo declared in
# two manifests is not a style problem: `fullsend repos install -f <file>` and
# `repos status -f <file>` treat the file they are given as the whole truth, so
# two declarations mean two opinions about the same repo — one install reverts
# the other, and the drift report never goes quiet.
set -euo pipefail

[[ "$#" -gt 0 ]] || { echo "usage: check-manifest-overlap.sh <manifest>..." >&2; exit 1; }

python3 - "$@" <<'PY'
import sys
from collections import defaultdict

import yaml

owners = defaultdict(list)
for path in sys.argv[1:]:
    doc = yaml.safe_load(open(path)) or {}
    for forge in ("github", "gitlab"):
        section = doc.get(forge) or {}
        for entry in section.get("repos") or []:
            name = entry.get("name")
            if name:
                owners[name].append(path)

duplicates = {name: paths for name, paths in owners.items() if len(paths) > 1}
for name, paths in sorted(duplicates.items()):
    print(f"  FAIL {name} is declared in: {', '.join(paths)}")
print(f"checked {len(sys.argv) - 1} manifest(s), {len(owners)} repositories, {len(duplicates)} duplicate(s)")
sys.exit(1 if duplicates else 0)
PY
