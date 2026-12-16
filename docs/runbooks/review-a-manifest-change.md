---
title: review-a-manifest-change
type: runbook
description: Render two revisions and classify a manifest change per repository before it merges.
---

# review-a-manifest-change — see what a manifest change does to each repository

One job: render both sides of a manifest change and read the per-repository
verdict before merging.

## When to use

- Any pull request that edits `manifests/**/repos.yaml` or a
  `shim-policy.yaml` sidecar: a bump, an adoption, a configuration change, a
  move between manifests.
- An `expected-drift.yaml`-only edit changes no bytes: `review` reports that no
  repository is touched, and the manifest checks are its review.
- Not: one repository that already drifted (use
  [Converge a repository](converge.md)), or release-note material for a bump
  (`bump-review` gathers that; this command renders the effect).
- On a pull request that touches `manifests/`, the `fleet-review` job composes
  one comment from the gate's artifact, `fleet health`'s findings and the axis
  — the same axis check you run here, by hand.

## Inputs

- Working (this run): `<base>` and `<head>` — git revisions in this repository,
  normally `origin/main` and `HEAD`.
- Reference (every run): `hack/review.py`
- Reference (every run): `hack/fleet.py`
- Reference (every run): `skills/fullsend-fleet/SKILL.md`

## Steps

1. Fetch and choose the range:

   ```
   git fetch origin main
   ```

   Base is `origin/main`; head is `HEAD` on the change branch.

2. Render and classify:

   ```
   skills/fullsend-fleet/fleet review origin/main HEAD
   ```

   Every repository whose base and head sides exist is rendered twice — once at
   the base side, once at the head side — into private temporary clones. A
   removal is reported without rendering (a `changes` verdict); a repository
   the head manifest does not declare at all, without that classification, is
   `breaks`. Each rendered side is the deliverable `fleet preview` would
   print: managed set, non-managed pins, shim fix-up. It needs a token when at
   least one repository is renderable.

   `--format md` (the default) is a pull-request comment; `--format json` is
   for an agent.

   A `problem:` before any table means the review could not start — a revision
   that cannot be read, or manifests that disagree on `fullsend_ref`. Fix that
   and rerun.

3. Read the axis. `review` decides it from the diff, not from the caller:

   - **pin** — a `github.fullsend_ref` moved. The CLIs vary; the manifests are
     held constant.
   - **config** — the manifests vary; the pin is held.

   A pin-bump range that also edits declarations, a manifest-wide setting or a
   shim policy gets a note: the pin axis holds the head manifests on both
   sides, so those edits are not isolated. Review that part as a separate
   range.

4. Read the table. Every repository gets `same`, `changes`, `breaks` or
   `could-not-check`. On a pin bump a second verdict is appended:
   `regression` (the old CLI rendered, the new one did not), `repaired` (the new
   CLI rendered where the old one did not) or `both-fail`. `needs-newer-ref`
   marks a head manifest that parses at the new pin but not at the base pin.

5. Act on the verdict:

   - `breaks` — do not merge; fix the declaration or the pin.
   - `could-not-check` — a gap (clone, authentication, toolchain), never a
     pass; fix it and rerun.
   - `changes` — read the note naming the changed paths; that is what the
     change delivers.
   - `same` — nothing to do.

## Check

`skills/fullsend-fleet/fleet review origin/main HEAD` exits:

- 0 — every repository is `same`, or nothing is touched.
- 1 — a change, a break, or `needs-newer-ref`.
- 2 — a repository could not be checked, or the review could not start (then
  only `problem:` is printed).

## Rollback

Nothing to roll back: each side renders in a private temporary clone that is
removed when the command finishes. No manifest, checkout or repository changed.
