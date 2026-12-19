---
title: recover-a-failed-apply
type: runbook
description: Read what an apply or converge refused, undo the local effects, and rerun.
---

# recover-a-failed-apply — when apply or converge stops

One job: name the failure from the line the driver printed, undo what is safe
to undo, and rerun the same command.

## When to use

- `fleet apply` or `fleet converge` exited 1 or 2.
- Not: a repository that simply drifted. Use [Converge a
  repository](converge.md).

## Inputs

- Working (this run): the command's output — the `problem:` line and the
  `converge: repo=... decision=... reason=...` line.
- Working (this run): `<manifest>` and, for a local run, `<checkout>`.
- Reference (every run): `hack/fleet.py`
- Reference (every run): `hack/keep_drift.py`

## Steps

1. Find the line. The driver prints `problem:` for a condition it cannot
   judge; a converge or fixup also prints a decision line naming the stage that
   stopped; an install failure prints its own output. Use this table before
   changing anything:

   | line | meaning | action |
   |---|---|---|
   | `no GitHub token: set GH_TOKEN...` | the driver could not find a token | export `GH_TOKEN`, or run `gh auth login`, and rerun |
   | `refusing: the manifest is dirty` | install would rewrite a manifest with uncommitted changes | commit or stash the manifest; never install over a dirty one |
   | `refusing: the manifest changed during the dry run` | something edited the manifest between the two installs | stop the editor or hook, then rerun `apply` |
   | `cannot find the merge base with origin/main` | `status`/`bump-review` has no base to judge | `git fetch origin main`, then rerun |
   | `go is not on PATH` / `cosign is not on PATH` | the toolchain cannot be built or verified | install the tool or set `COSIGN`; see the skill |
   | `... is not a release tag` | `github.fullsend_ref` is not `vX.Y.Z` | fix the manifest; agreement will fail too |
   | `signature` / `checksum` / `cannot resolve ... to a release commit` | the release asset or tag is not trustworthy | check the tag; the cache publishes nothing on failure |
   | install dry run exited non-zero | the manifest is invalid, a target is unreachable, or a new repository has no inference credentials | read its stderr; nothing was installed; for the last case see [Adopt a repository](adopt-a-repository.md), step 3 |
   | install exited non-zero after the dry run | the install itself failed | see step 3: the manifest may have been rewritten |
   | `fullsend agent update ... failed after N of M harness(es); the checkout is partially updated` | `pins` stopped mid-way | review the harness diff, then rerun `pins` or reset those files |

2. For a local run, undo only the local effects. The target repository has
   received nothing unless a pull request merged. Confirm with:

   ```
   git -C <checkout> status
   git diff -- <manifest>
   ```

   A manifest rewrite is expected: install records defaults in the file it was
   given. Commit it only if it is the change you meant; otherwise discard it
   and rerun from a clean file.

3. A failed converge names a reason. The reason is the stage that stopped, not
   a new problem:

   | reason | where it stopped | what to fix |
   |---|---|---|
   | `checkout-mismatch` | before install | the checkout's `origin` is not `<owner/repo>`; re-clone |
   | `manifest-refused` | dirty or untracked manifest | step 2 |
   | `renderer-missing` | target preflight | a policy names a file the pinned render does not produce, such as the Jira poller while polling is disabled; fix the policy or enable polling |
   | `install-failed` | install | the dry-run or install error above |
   | `pins-failed` | after install | the harness message above; the checkout is partially updated |
   | `decision-failed` | kept-drift | the fix-up could not map the declaration; run `fleet fixup` to see the full problem |

   `decision=leave-open reason=kept-differences` is not a failure: the branch
   carries a real change and should be committed and merged.

4. Rerun the same command. The driver is safe to repeat: `apply` dry-runs
   first and rechecks the manifest, `pins` and `fixup` refuse rather than
   guess, and the toolchain cache either serves a complete entry or publishes
   nothing.

5. There is no apply workflow yet. When the apply workflow lands
   (KFLUXDP-1462), a matrix leg will name the manifest and the repositories
   it touched; rerun those and those only.

6. Do not hand-edit a managed file to "fix" the failure. It has no marker of
   its own and the next install overwrites it. Fix the manifest, the policy or
   the pin instead.

## Check

`fleet validate <manifest>` must exit 0 (shape, overlap, sidecars, pair), and
the repository must be installed with no undeclared drift fields — read them
in `fullsend repos status --json -f <manifest>`. `fleet status` alone cannot
prove that: it is change-scoped and reports undeclared drift only for entries
whose declaration changed.

## Rollback

Install's file writes arrive as the pull request: closing it leaves the
default branch unchanged. Discard a manifest rewrite with `git restore --
<manifest>`. Discard local pins and fix-up work with `git -C <checkout>
reset --hard origin/<branch>`.

Install also writes repository variables and secrets **outside** the pull
request, so after a real or partially-failed install those remain even though
the pull request can be closed. Before rolling back, read the install output
to see which variables and secrets were written, and restore or revoke them
by hand; `git restore` and closing the pull request do not touch them. The
names install writes are listed in
[The managed set](../concepts/managed-set.md).
