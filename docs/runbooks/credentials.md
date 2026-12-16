---
title: credentials
type: runbook
description: The two GitHub Apps, what each job may mint, where each key lives, and how to rotate one.
---

# credentials — grant, check and rotate the control plane's keys

One job: keep the write key out of pull requests, give the read path only what
it needs, and replace a key without a gap.

## When to use

- A job says it has no token, or reports `unauthorized`.
- An App key is being rotated, or a permission is being narrowed.
- Not: a token for your own local loop. That is the operator's, and it is
  explained below. The gate app's key is the one in use today; the apply
  app's is future.

## Inputs

- Working (this run): the App being changed — `konflux-ci-fullsend-gate` or
  `konflux-ci-fullsend-apply`.
- Reference (every run): `MIGRATION.md` — the prerequisites for this repository.
- Reference (every run): `hack/fleet.py` — how the local loop finds a token.
- Reference (every run): `skills/fullsend-fleet/SKILL.md` — the local guardrails.

## Current state

The gate app is in use and the apply app is not. `manifest-check.yml` rolls
`fleet-pin`, `manifest-overlap`, `validate-manifest (<manifest>)` and
`status-gate` into `manifests-checked`: the `status-gate` job queries the live
fleet once per changed manifest with a Contents-read, Metadata-read token
minted from the gate app (`vars.FULLSEND_GATE_APP_ID`,
`secrets.FULLSEND_GATE_PRIVATE_KEY`), next to the read-only `GITHUB_TOKEN`
the rest of the job uses. The `fleet-review` job holds only the workflow's
`GITHUB_TOKEN` — `pull-requests: write`, `contents: read` — and composes its
comment from the gate's `status-gate` artifact. A fork pull request cannot
mint the gate token — its credential step exits 2 before any query runs — so
it fails the gate rather than passing unchecked; the review is advisory.
There is no apply workflow yet, so the apply side of the
table below is the target, not a description of this repository.

`MIGRATION.md` still records the earlier single-App shape
(`KONFLUX_CI_SYNC_APP_ID` / `KONFLUX_CI_SYNC_PRIVATE_KEY`) and the environment
`fullsend-apply-konflux-ci`. The two Apps below supersede that: one App cannot
serve both jobs, because a pull-request job cannot read an environment secret,
so the key a PR can reach must be incapable of writing.

## The two Apps

| app | used by | repository permissions | where its key lives |
|---|---|---|---|
| `konflux-ci-fullsend-gate` | the pull-request status check and the nightly drift report | Contents read; the mint narrows it to `permission-contents: read` and `permission-metadata: read` | repository variable `FULLSEND_GATE_APP_ID` and repository secret `FULLSEND_GATE_PRIVATE_KEY` |
| `konflux-ci-fullsend-apply` | convergence after a manifest merges | Contents write, Workflows write, Pull requests write, Secrets write, Variables write, Metadata read | environment `fullsend-apply-konflux-ci`: variable `FULLSEND_APPLY_APP_ID`, secret `FULLSEND_APPLY_PRIVATE_KEY` |

Both Apps are installed on the `konflux-ci` repositories — all of them, or at
minimum the managed set plus `.fullsend`. Neither needs a webhook, and neither
gets a permission the table does not list. The gate App's registered
permissions are not recorded in this repository; the mint-time narrowing the
workflow enforces (`permission-contents: read`, `permission-metadata: read`)
is the constraint that must not widen.

The scopes are the point:

- The gate key is a **repository** secret because pull-request jobs can read
  it. It can read, so that is all it can do.
- The apply key is an **environment** secret. The environment is restricted to
  `main` and has required reviewers, so a pull request cannot read it. It can
  write, so a pull request must never reach it.

## What each job may mint

Jobs that need the App mint an installation token with
`actions/create-github-app-token`, then hand it to the pinned CLI:

- the **`status-gate` job** mints the gate App's token and queries
  `fullsend repos status --json` for each changed manifest; it is narrowed at
  mint time to `permission-contents: read`;
- the **nightly drift report** is planned: it mints the gate token for status
  and uses the workflow's own `github.token` (with `issues: write`) to open,
  update or close the drift issue;
- **apply** mints the apply App's token and runs `fullsend repos install`; it
  never appears in a pull-request-triggered job, and the install never passes
  `--direct`.

In the running gate and in the design, a missing or rejected credential is a
**could-not-check**, never a pass: the gate fails the run naming the missing
variable, fork pull requests cannot mint the gate token, and the planned
nightly report stays green with a notice naming what is missing.

## The operator's token

The local loop does not use either App. It runs on the operator's own token,
found by the order in [the driver](../concepts/driver.md); whatever that
account can do is what the local `apply` can do. Use an account that can write
the target repositories, and never put its token in this repository or a
workflow. The driver never stops because it could not read the token's
identity — only because it could not find one.

## A different "mint"

`github.mint_url` in a manifest is not a GitHub App. Install writes it into the
managed repository as the `FULLSEND_MINT_URL` variable, and the shim there uses
that URL to mint short-lived runtime credentials. Rotating a GitHub App key and
changing `mint_url` are unrelated operations.

The Jira poller has its own credentials, stored in the managed repository:
`FULLSEND_JIRA_TOKEN`, plus `FULLSEND_JIRA_EMAIL` or the client ID/secret pair
for the account type. They belong to a dedicated non-human Jira account, and
their scopes are listed in [`MIGRATION.md`](../../MIGRATION.md), section 6.

## Steps

The repository records no rotation procedure as of KFLUXDP-1503. These are the
steps the storage above implies; keep the old key active until the new one is
proven.

1. Identify the App and its scope from the table above: the gate's key is a
   repository secret; the apply key is an environment secret restricted to
   `main`.
2. In the App's settings, generate a new private key. Do not revoke the old one
   yet.
3. Update the secret in that scope: `FULLSEND_GATE_PRIVATE_KEY` for the gate,
   `FULLSEND_APPLY_PRIVATE_KEY` in `fullsend-apply-konflux-ci` for apply. Update
   the matching `*_APP_ID` variable only if the App itself changed.
4. Prove the new key on the next run that uses it: a pull request that
   changes a manifest for the gate, and an apply dispatch for apply, once one
   exists. There is no local command that mints the token; the workflow does
   with `actions/create-github-app-token`. The gate app is in use today, so its
   rotation can be proven by such a pull request; the apply app is not in use
   yet, so keep both keys active and rotate when the apply job lands.
5. Revoke the old private key in the App's settings.

A rotation that skips step 4 and revokes first takes the gate or apply offline
with no fallback. Neither the driver nor the workflow caches a token.

## Check

- The gate App has no write permission, and its key is not reachable from a
  pull request with write scope.
- The apply key is only readable inside `fullsend-apply-konflux-ci`, restricted
  to `main` with required reviewers.
- A job with no usable credential exits 2 (local) or fails as could-not-check
  (CI). It never prints a verdict.

## Rollback

Re-enable the previous key in the App settings if the new one fails step 4,
then restore the old secret value. Revoking the old key is the last step, so a
failed rotation is a secret update away from the previous state.
