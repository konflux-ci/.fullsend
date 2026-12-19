---
title: adopt-a-repository
type: runbook
description: Declare a repository in exactly one manifest and deliver its first install.
---

# adopt-a-repository — declare a repository fullsend should manage

One job: add one repository to the manifest that owns it, prove the change, and
let the first install run.

## When to use

- A repository should become fullsend-managed.
- Moving a repository from the fleet staging manifest to a team manifest is the
  same change: delete it from one file and add it to the other in **one**
  commit, so it is never declared twice and never missing.
- Not: repairing a repository that already has drift. Use
  [Converge a repository](converge.md).

## Inputs

- Working (this run): `<manifest>` — the one that will own the repository:
  `manifests/konflux-ci/repos.yaml` (fleet staging) or
  `manifests/konflux-ci/<team>/repos.yaml`. Every command below uses that same
  path.
- Working (this run): `<owner/repo>` — the repository being adopted.
- Working (this run): the `shim-policy.yaml` and `expected-drift.yaml` beside
  `<manifest>` — only when the repository keeps a declared difference.
- Working (this run): `<gcp-project>` and `<mint-project>` — only when step 3
  provisions them.
- Reference (every run): `hack/check-manifest-overlap.sh`
- Reference (every run): `hack/plan_apply.py`
- Reference (every run): `skills/fullsend-fleet/SKILL.md`

## Steps

1. Choose the one manifest that owns the repository. Team manifests are
   authoritative for the repositories they list; the fleet manifest is the
   staging ground. A repository must be declared in exactly one file, because
   install and status treat the file they are given as the whole truth.

2. Add the entry, copying the shape of a neighbouring one. The `config:` block
   must reproduce every non-default setting the repository carries today —
   `kill_switch`, `roles`, `allowed_remote_resources`, `runtime` and the rest —
   or the first render will not match it. Adopting a repository whose
   `.fullsend/config.yaml` has no ownership marker is the real work: install
   and status refuse a markerless overlay, so land the adoption change in the
   repository first ([`MIGRATION.md`](../../MIGRATION.md), step 1).

3. Provision the infrastructure install does not create. The pinned
   `repos install` requires GCP WIF and the mint to exist first, and the driver
   runs neither. Use the pinned CLI — `fleet toolchain` prints its cache path:

   ```
   TOOLCHAIN=$(skills/fullsend-fleet/fleet toolchain <manifest> | sed -n 's/^toolchain: //p')
   "$TOOLCHAIN/fullsend" inference provision konflux-ci --project <gcp-project> --dry-run
   "$TOOLCHAIN/fullsend" mint enroll <owner/repo> --project <mint-project> --dry-run
   ```

   The org-scoped form of `inference provision` creates the WIF pool and
   provider once for the org, which is what the fleet uses; the repo-scoped
   form is the alternative. `mint enroll` is per repository (org enrollment was
   removed). Drop `--dry-run` to apply. `"$TOOLCHAIN/fullsend" inference status
   konflux-ci --project <gcp-project>` prints the provider resource name and
   the values install writes.

   If the repository has no existing inference secrets, declare those values in
   its entry, because `fleet apply` and `fleet converge` pass neither
   `--vertex-project` nor `--vertex-wif-provider`:

   ```yaml
   config:
     inference:
       project: <gcp-project>
       wif_provider: projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<id>
   ```

4. Prove the repository is declared once:

   ```
   bash hack/check-manifest-overlap.sh manifests/*/repos.yaml manifests/*/*/repos.yaml
   ```

5. If the repository keeps a runner or event difference the render cannot
   produce, declare it now — steps 2 to 5 of [Hold a shim
   difference](hold-a-shim-difference.md). Do not adopt it with the difference
   undeclared; the next install reverts it and the gate reports drift.

6. Validate the manifest and its sidecars:

   ```
   skills/fullsend-fleet/fleet validate <manifest>
   ```

7. Commit the entry — `plan` and `review` read git revisions, not your working
   tree, so the adoption entry must be committed first:

   ```
   git add <manifest> <sidecar if any>
   git commit -m "chore(KFLUXDP-<ticket>): adopt <owner/repo> into the fleet"
   ```

8. Plan the change against the base. The new repository must appear once, with
   `"change": "added"` and `"install": true`:

   ```
   skills/fullsend-fleet/fleet plan origin/main HEAD
   ```

9. Review the change. The new entry must render at the pin and appear as
   `changes`, not `breaks`:

   ```
   skills/fullsend-fleet/fleet review origin/main HEAD
   ```

   The verdicts are explained in [Review a manifest
   change](review-a-manifest-change.md).

10. Preview the first install before any pull request exists, with
   `fleet preview` as described in [Preview an
   install](preview-an-install.md); nothing is written to the repository:

   ```
   skills/fullsend-fleet/fleet preview <manifest> <owner/repo>
   ```

11. Merge the manifest pull request. For the first install, the branch does
   not exist until install runs, so open it first — `fleet apply <manifest>`,
   or the Apply Manifest workflow when it lands — then fetch and switch to the
   branch install opened and run [Converge a
   repository](converge.md) against it. Converge on the default branch would
   put the pins and the fix-up where they cannot ship. Review the pull
   request; it is the first render the repository receives.

## Check

- `check-manifest-overlap.sh` exited 0.
- `fleet validate` exited 0.
- `fleet plan origin/main HEAD` shows one `added` record with
  `install: true`.
- `fleet review origin/main HEAD` shows the new repository as `changes`, never
  `breaks`.
- The preview produced the expected diff, or no diff when the repository
  already matches the render.
- After the first install merges, the `status-gate` artifact for this PR (or
  `fullsend repos status --json -f <manifest>`) shows the repository installed
  and clean.

## Rollback

Remove the entry in a new commit. If install already opened a pull request,
close it: nothing reaches the repository until that pull request merges. If a
shim declaration was added, remove it and its expected-drift entry in the same
rollback commit.
