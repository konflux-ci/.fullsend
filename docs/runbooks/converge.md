---
title: converge
type: runbook
description: Bring one repository back to its declaration, or finish the install branch that does.
---

# converge — repair a drifted repository

One job: run install, the non-managed pins and the shim fix-up in the order the
driver defines, then decide whether the install pull request still carries
anything.

## When to use

- One repository no longer matches its manifest, or its install pull request
  needs the pins and the fix-up applied before it can merge.
- Not: a fleet-wide release bump. Use [Bump the CLI](bump-the-cli.md); it ends
  in this runbook per repository.

## Inputs

- Working (this run): `<manifest>` — the one that declares the repository.
- Working (this run): `<owner/repo>`.
- Working (this run): `<checkout>` — a clone whose `origin` names `<owner/repo>`,
  checked out on the branch install opened.
- Reference (every run): `hack/keep_drift.py`
- Reference (every run): `hack/rewrite_pins.py`
- Reference (every run): `hack/fleet.py`

## Steps

1. Fetch and look at the drift first. `status` judges the manifest against the
   merge base with `origin/main`, so the base must exist locally:

   ```
   git fetch origin main
   skills/fullsend-fleet/fleet status <manifest>
   ```

2. See what converge would deliver, without installing. `fleet preview`
   (described in [Preview an install](preview-an-install.md)) renders the
   deliverable into a throwaway clone and ends with a decision line:

   ```
   skills/fullsend-fleet/fleet preview <manifest> <owner/repo>
   ```

   `removal-to-deliver` means install would delete a managed file; the fix-up
   never deletes, so expect the install branch to carry that deletion.

3. Work in a checkout whose `origin` names the repository. `converge` refuses
   a checkout for another repository, and the fix-up refuses a remote default
   commit that is not fetched locally.

   If the install branch already exists (the repository was adopted before, or
   install ran recently), position the checkout on it:

   ```
   git clone https://github.com/<owner/repo> <checkout>
   git -C <checkout> switch <fullsend/scaffold-install>
   ```

   For the first install of a new repository, that branch does not exist yet:
   merge the manifest pull request, run `fleet apply <manifest>` to open the
   install pull request — or wait for the Apply Manifest workflow, when it
   lands — then fetch and switch to the branch it opened. Converge must run
   against the install branch: on `main` it puts the pins and the fix-up where
   they cannot ship.

4. Preview the install itself, without installing:

   ```
   skills/fullsend-fleet/fleet converge <manifest> <owner/repo> <checkout> --dry-run
   ```

   It ends with `decision=pending reason=dry-run` and writes nothing.

5. Run it for real:

   ```
   skills/fullsend-fleet/fleet converge <manifest> <owner/repo> <checkout>
   ```

   The order is fixed in the driver: dirty-manifest check, toolchain, target
   preflight, install dry run, install, `pins`, kept-drift. A failure at any
   step prints `decision=leave-open` with the reason and stops.

6. Read the last line:

   ```
   converge: repo=<owner/repo> decision=close reason=nothing-to-deliver
   converge: repo=<owner/repo> decision=leave-open reason=kept-differences
   ```

   `close` means the branch is byte-equal to the remote default after the
   declaration is applied: close the pull request. `leave-open` means it
   carries a real change.

7. If it is `leave-open`, review and deliver the local work. `converge` never
   commits or pushes; `pins` and the fix-up have modified `<checkout>`:

   ```
   git -C <checkout> diff
   git -C <checkout> add -A
   git -C <checkout> commit -m "chore(KFLUXDP-<ticket>): converge to the <tag> managed install"
   git -C <checkout> push
   ```

   Keep the subject and body within 72 columns and add a `Signed-off-by`
   trailer where the repository requires one. If install advanced the branch,
   fetch and rebase before pushing. For installer-generated branches,
   `hack/standardize-commits.sh` rewrites the message to that shape.

8. If you only need the fix-up on an existing branch — the install already ran
   and the branch exists — run it alone:

   ```
   skills/fullsend-fleet/fleet fixup <manifest> <owner/repo> <checkout>
   ```

   It reports `fixup: repo=<owner/repo> decision=<close|leave-open>
   reason=<reason>`. The module behind it can also be run directly, and prints
   the same decision as `keep-drift: repo=...`:

   ```
   python3 hack/keep_drift.py <manifest> <owner/repo> <checkout>
   ```

   It exits 0 when it reaches a verdict, and 2 when it cannot map the
   declaration.

## Check

`fleet status` is change-scoped: it judges the manifest against the merge
base with `origin/main` and reports undeclared drift **only for entries whose
declaration changed**. A repository with existing undeclared drift but an
unchanged declaration does not fail this check. To verify the repository is
clean, read the drift rows for it in `fullsend repos status --json -f
<manifest>` — it must be installed with no undeclared fields — and confirm the
converge decision line: `close` when there is nothing to deliver, `leave-open`
when there is. A repository whose only remaining difference is declared reports
it in a note and does not fail either.

## Rollback

Install's file writes arrive as the pull request: closing it leaves the
default branch unchanged. The local checkout is disposable — `git -C
<checkout> reset --hard origin/<branch>` discards the pins and the fix-up.
Install also writes repository variables and secrets **outside** the pull
request, so closing it does not undo those; see
[The managed set](../concepts/managed-set.md).
