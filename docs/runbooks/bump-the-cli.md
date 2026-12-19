---
title: bump-the-cli
type: runbook
description: Move the fleet to a new fullsend release and re-render what the ref selects.
---

# bump-the-cli — move the fleet to a new release

One job: change `github.fullsend_ref` everywhere at once, review what the new
release changes, and re-render each managed repository.

## When to use

- A new fullsend release should reach the fleet.
- Not: declaring a new repository, or repairing one repository that drifted.
  Use [Adopt a repository](adopt-a-repository.md) or
  [Converge a repository](converge.md).

## Inputs

- Working (this run): `manifests/**/repos.yaml` — every manifest, in one commit.
- Working (this run): `<tag>` — the release being adopted, for example `v0.58.0`.
- Working (this run): `FROM` and `TO` — git revisions in this repository, not
  release tags. `origin/main` and `HEAD` on the bump branch.
- Reference (every run): `hack/check_fleet_pin.py`
- Reference (every run): `skills/fullsend-fleet/SKILL.md`

## Steps

1. Fetch and branch from the current main:

   ```
   git fetch origin main
   git switch -c bump-<tag> origin/main
   ```

2. Set `github.fullsend_ref: <tag>` in **every** `manifests/**/repos.yaml`, in
   one commit. A partial bump fails `pin-agreement`, so prove there is one
   value before you commit:

   ```
   grep -rn "fullsend_ref:" manifests
   ```

3. Validate the whole tree. This proves agreement first, then builds the one
   toolchain from the first manifest in sorted order, then runs the overlap,
   expected-drift, shim-policy and `validate-manifest` checks:

   ```
   skills/fullsend-fleet/fleet validate
   ```

4. Gather the review material for the range. The command prints dry-run
   output, release notes, the manifest diff, the schema delta and breaking
   markers; assess it in the order the skill gives:

   ```
   skills/fullsend-fleet/fleet bump-review origin/main HEAD
   ```

   Lead with any dry-run failure, and give the exact YAML edit it needs. Do not
   merge while the staleness line says `STALE`.

5. Classify the change per repository. `bump-review` gathers the material;
   `review` renders both pins and reports each repository's verdict:

   ```
   skills/fullsend-fleet/fleet review origin/main HEAD
   ```

   Read the axis and the table before opening the pull request; the verdicts
   are explained in [Review a manifest
   change](review-a-manifest-change.md).

6. Open the pull request and let the gate pass. The bump commit changes only
   the ref lines.

7. After the merge, re-render each managed repository. The new ref selects a
   new renderer, so nothing downstream moves by itself:

   - Run [Converge a repository](converge.md) per repository. When the apply
     workflow lands (KFLUXDP-1462), it opens those pull requests on merge
     instead.
   - On each install branch, `pins` moves the `uses:` refs, action `version:`
     values and no-base sandbox images install does not own, and
     `fullsend agent update` moves harness `base:` refs and digests.
   - A repository with a [shim declaration](hold-a-shim-difference.md) gets the
     fix-up applied on that branch.

8. Check the rendered references in this repository. `toolchain` prints the
   resolved `ref` and `commit`; the check compares every
   `fullsend-ai/fullsend/...@<sha>  # <tag>` line under `.github` with them:

   ```
   skills/fullsend-fleet/fleet toolchain manifests/konflux-ci/repos.yaml
   python3 hack/check_fleet_pin.py refs --tag <tag> --commit <commit> .github
   ```

## Check

- `fleet validate` exited 0 and named every manifest.
- `bump-review` printed material with `staleness: fresh`.
- `fleet review` exited 0, or every non-`same` repository was explained.
- `check_fleet_pin.py refs` exited 0.
- Each managed repository's install pull request is merged, and
  `skills/fullsend-fleet/fleet status <manifest>` reports no undeclared drift
  for it.

## Rollback

First establish whether any install pull request merged at the new pin —
those repositories would have received the newer render.

- None merged: revert the bump commit, open a pull request for that, and close
  the install pull requests the bump opened; they carry the new render and
  closing them loses nothing.
- Some merged: reverting the pin alone strands those repositories at the
  newer release — the next converge re-renders at the reverted ref and may
  move them back. Either leave the fleet at the new pin and close the bump
  instead, or re-converge each merged repository at the reverted ref with
  `fleet converge <manifest> <owner/repo> <checkout>` after the revert is
  verified.

Expected-drift declarations are unaffected by a bump — they name fields, not
versions — so they need no edit either way. Install also writes repository
variables and secrets outside the pull requests; reverting the pin does not
undo those, see [The managed set](../concepts/managed-set.md).
