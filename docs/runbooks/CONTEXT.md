---
title: runbooks
type: contract
description: The shape every runbook follows, and how a runbook is checked.
---

# runbooks — one operation per file

One job: walk an operator through an operation the fleet performs repeatedly,
using the commands that exist in this repository.

## Inputs

- Reference (every run): `docs/_templates/runbook.md` — the blank every runbook is stamped from.
- Reference (every run): `docs/_tools/links.py` — the check below.
- Reference (every run): `skills/fullsend-fleet/SKILL.md` — the command set and its guardrails.

Do not load: every other runbook. A runbook links the one it hands off to.

## Process

1. Copy `../_templates/runbook.md`; do not start from a blank page.
2. Keep the five sections: **When to use**, **Inputs**, **Steps**, **Check**,
   **Rollback**. Omit none; write "not applicable, because…" if one is empty.
3. Every step that runs something names the command with its real arguments,
   and every command is run from the repository root. Verify the arguments
   against the tool's `argparse` block before writing them down.
4. Inputs split working (this run: a manifest path, an `owner/repo`, a
   checkout) from reference (every run: the tool that does the work).
5. A step must not depend on a fact that only lives in a ticket. If the fact
   is not in this tree, say so in the runbook rather than inventing it.

## Output

- One `.md` per operation in this folder, linked from [`../README.md`](../README.md).

## Check

Run from the repository root; it must exit 0, and a reader following only the
runbook must reach the same verdict the command prints:

```
python -I docs/_tools/links.py .
```
