---
title: driver
type: concept
description: hack/fleet.py holds the logic; workflows check out, authenticate and call it.
---

# driver — one place for the logic

One job: explain why `hack/fleet.py` is the only place a decision lives, and
what a workflow is allowed to do around it.

## The driver

[`hack/fleet.py`](../../hack/fleet.py) is the shared local and CI driver. Every
verdict it prints comes from a tool in `hack/`: the checks CI also runs
(`check_fleet_pin.py`, `check-manifest-overlap.sh`,
`check_expected_drift.py`, the pinned `validate-manifest`, `check_status.py`,
`plan_apply.py`, `drift_report.py`), and `review.py`, which classifies two
render sets once they exist. The driver resolves the inputs those tools need — the selected
ref's commit, the agents commit, the sandbox image — sequences them, and
enforces its own guardrails.

It is split so the same verdict can be produced twice:

- `judge_*` functions take already-read text and return a verdict plus an exit
  status, with no I/O;
- `cmd_*` functions do the reading, git and subprocess work, and print.

The commands are `validate`, `status`, `plan`, `apply`, `drift`,
`bump-review`, `pins`, `converge`, `fixup`, `preview`, `review`,
`review-comment`, `health` and `toolchain`. What each one does, and which tool does the work, is in
[`skills/fullsend-fleet/SKILL.md`](../../skills/fullsend-fleet/SKILL.md); the
operator entry point is the small shim `skills/fullsend-fleet/fleet`, which
runs `python3 hack/fleet.py`.

`preview` and `review` render into throwaway clones and never install: they
show what converge would deliver, not what the installer is about to write to
a live repository.

## Exit status is the contract

- **0** — pass, or nothing to do.
- **1** — fail, changed, or refused. For `pins` this means the checkout was
  modified and needs review.
- **2** — could not check. This is never a pass: a missing tool, a manifest
  without a ref, an unreadable base, an unparseable policy, or no token at
  all — the token's presence is required; its identity is not. An
  installation token cannot answer `GET /user`, so the driver prints the login
  when it can and carries on otherwise.

A runbook's **Check** section reads this code, not a sentence.

## What a workflow may do

A workflow checks out, authenticates, and calls the driver. It does not
reimplement a decision in YAML: a rule added to a workflow is a rule the local
loop does not have, so a green in CI and a green on a laptop would stop meaning
the same thing.

Today the pull-request gate is the driver, called in three jobs: `fleet-pin`
builds the one verified toolchain with `hack/fleet.py toolchain`; `status-gate`
judges each changed manifest with `hack/fleet.py status --payload --write`, on
a read-only token minted from the gate app; and `fleet-review` reads the
gate's `status-gate` artifact, adds the findings `hack/fleet.py health`
reports over the files fullsend does not manage, and posts or updates one
comment with `hack/fleet.py review-comment`. `manifests-checked` requires the
overlap, validate and status-gate checks plus fleet-pin — `fleet-review` is
advisory and is not required. There is no drift or apply workflow yet; the
repository root
[`README.md`](../../README.md) tracks which tickets add them.

## Authentication

The commands that talk to a forge use the operator's own token, in this order:
`GH_TOKEN`, then `GITHUB_TOKEN`, then `gh auth token`, then the entry in the
git credential store. Identity is advisory: `GET /user` is unavailable to
installation tokens, so the driver prints the login when it can and carries
on with the token otherwise; only its presence is required. The same token is
handed to the pinned CLI, which does not read the credential store itself.

`plan` is offline. `validate` is offline after its first run, which downloads
and verifies the selected ref's toolchain. `status`, `drift`, `apply`,
`bump-review`, `preview`, and `review` when it renders, need a token;
`status` also takes `--payload FILE` to judge a payload already collected and
`--write DIR` to publish its verdict.

CI credentials are a separate subject: see [credentials](../runbooks/credentials.md).

## Guardrails it enforces

The full list is in the skill; these are the ones a runbook depends on:

- one ref, one toolchain, in a private cache, published only when complete;
- `FULLSEND_SRC` points at the pinned checkout the CLI was built from;
- a manifest without `github.fullsend_ref` stops the run;
- `apply` refuses a dirty or untracked manifest, rechecks it immediately before
  the real install, and never passes `--direct`;
- `apply` is a dry run first;
- `fixup` and `converge` refuse a renderer that is not private, complete and
  operator-owned.

## What it is not

The driver does not replace the pull-request gate or the nightly report.
Nothing in it blocks a merge, and nothing in it runs on a schedule. It gives
the operator the same verdicts over a checkout they already have, on their own
token.
