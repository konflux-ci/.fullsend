---
title: preview-an-install
type: runbook
description: See what an install would write or a converge would deliver, and produce the branch yourself.
---

# preview-an-install — see the bytes before accepting a pull request

One job: render what an install would write or a converge would deliver for one
repository, diff it against the default branch, and optionally leave
commit-ready files.

## When to use

- You want to see install's bytes before accepting its pull request, or the
  first install for a repository before any pull request exists.
- You want the declared deliverable — render, non-managed pins, shim fix-up —
  that a converge would produce.
- Not: a permanent runner or event difference. Declare it in
  `shim-policy.yaml` ([Hold a shim difference](hold-a-shim-difference.md)); the
  raw render must not be committed for a repository that declares one.
- Not: classifying a whole manifest change across repositories. That is
  [Review a manifest change](review-a-manifest-change.md).

## Inputs

- Working (this run): `<manifest>` — the one that declares the repository.
- Working (this run): `<owner/repo>`.
- Working (this run): `<dir>` — where `--write` leaves the files, outside the
  target repository.
- Reference (every run): `hack/fleet.py`
- Reference (every run): `hack/preview-change.py`
- Reference (every run): `hack/release-facts/main.go`

## Steps

There are two previews, and they answer different questions.

1. **What would install write?** `preview-change.py` renders the pinned
   release's owned files and diffs them against **`main`** — it fetches the
   files at that literal ref, regardless of the repository's default branch,
   so a repository whose default branch is not `main` cannot use this command;
   use `fleet preview` instead. Nothing is written to the repository. It
   requires a github.com credential in the **git credential store**
   (`git credential fill`) — it does not accept `GH_TOKEN`, `GITHUB_TOKEN` or
   `gh auth token`. If your credential helper is `gh`, point git at it (for
   example `git config --global credential.helper '!gh auth git-credential'`)
   or push any branch once; the pinned toolchain is also required:

   ```
   hack/preview-change.py <manifest> <owner/repo>
   ```

   These are the **raw render**. Do not commit them for a repository that
   declares a difference in `shim-policy.yaml`: the declaration is not applied
   here, so committing the raw bytes would revert it.

2. **What would converge deliver?** `fleet preview` clones the repository into
   a private temporary directory, renders the managed set, runs the pins
   install does not write, applies the shim policy, and diffs against the
   clone's default branch. It never installs and never touches a working tree:

   ```
   skills/fullsend-fleet/fleet preview <manifest> <owner/repo>
   ```

   It ends with `decision=nothing-to-deliver`, `diff-to-deliver`,
   `removal-to-deliver` or `could-not-check`. This is the deliverable to
   publish, with any declared difference applied.

3. **Write the files out.** `--write DIR` writes the resulting files into
   `<dir>`; a managed file that would be removed is reported, not staged:

   ```
   skills/fullsend-fleet/fleet preview <manifest> <owner/repo> --write <dir>
   hack/preview-change.py <manifest> <owner/repo> --write <dir>
   ```

   Use the `fleet preview` form for a repository with a declaration, and the
   `preview-change.py` form only when you want the raw render.

4. Review the diff, copy `<dir>` into a branch of the target repository, commit
   and push it as a normal pull request. Close install's pull request if it
   exists.

## Check

- `fleet preview` exits 0 when nothing would be delivered, 1 when a diff or a
  removal is, and 2 when it could not check.
- `preview-change.py` exits 0 when the resulting files match the repository and
  1 when they differ.
- The target repository is untouched by either command; only `<dir>` received
  files.

## Rollback

Nothing was written to the repository's files; delete `<dir>`, or abandon the
branch you pushed. If install's pull request was closed, reopen it or rerun
install. Install also writes variables and secrets outside the pull request;
closing it does not undo them — see [Recover a failed
apply](recover-a-failed-apply.md).
