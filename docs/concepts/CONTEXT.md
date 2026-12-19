---
title: concepts
type: contract
description: What this shelf holds and how a concept file is checked.
---

# concepts — one fact, one home

One job: explain how the control plane works, one concept per file, so a
runbook can say "why" with a link instead of a paragraph.

## Inputs

- Reference (every run): `hack/fleet.py` — the driver the concepts describe.
- Reference (every run): `hack/release-facts/main.go` — which paths install owns, answered by the release.
- Reference (every run): `hack/check_fleet_pin.py` — pin agreement and rendered refs.
- Reference (every run): `hack/check_status.py` — what drift fields mean.
- Reference (every run): `hack/check_shim_policy.py` — the shim pair invariant.
- Reference (every run): `hack/check_expected_drift.py` — the forgiveness file.
- Reference (every run): `hack/keep_drift.py` — the fix-up that applies a shim.
- Reference (every run): `manifests/konflux-ci/integration/shim-policy.yaml` — a live declaration.

Do not load: the runbooks' steps (they link back here), or the whole
`manifests/` tree. A concept quotes only what it needs to prove its point.

## Process

1. One file answers one question. If a file starts answering two, split it.
2. Every claim names the file that proves it: a path in `hack/`, a manifest
   path, or a command whose `argparse` block is in the tree.
3. Steps belong in a runbook. The concept states the rule and links the
   runbook; it does not repeat the recipe.
4. A fact that is already in `README.md`, `MIGRATION.md`, or
   `skills/fullsend-fleet/SKILL.md` gets a link, never a copy.

## Output

- One `.md` per concept in this folder, linked from [`../README.md`](../README.md).

## Check

Run from the repository root; it must exit 0 with no broken link or input:

```
python -I docs/_tools/links.py .
```
