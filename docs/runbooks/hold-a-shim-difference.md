---
title: hold-a-shim-difference
type: runbook
description: Declare a runner or event difference, pair it with expected drift, and keep it through install.
---

# hold-a-shim-difference — keep a value the render cannot produce

One job: declare the difference in `shim-policy.yaml`, forgive the resulting
drift in `expected-drift.yaml`, and let the fix-up enforce it after install.

## When to use

- A repository must keep a `runs-on:` runner, a `runner_image:`, or a narrower
  shim `on:` block that the pinned release renders differently.
- Not: a difference that is only stale bytes. If the render's value is the one
  you want, converge instead of declaring.

## Inputs

- Working (this run): `manifests/konflux-ci/<team>/shim-policy.yaml` — beside
  the manifest that owns the repository.
- Working (this run): `manifests/konflux-ci/<team>/expected-drift.yaml` — the
  same directory.
- Working (this run): `<owner/repo>` and `<manifest>`.
- Reference (every run): `hack/check_shim_policy.py`
- Reference (every run): `hack/check_expected_drift.py`
- Reference (every run): `manifests/konflux-ci/integration/shim-policy.yaml`

## Steps

1. Confirm the repository is declared in exactly one manifest, the one whose
   directory holds the two files you are about to edit
   ([Adopt a repository](adopt-a-repository.md) if it is new).

2. Add one entry per managed file to `shim-policy.yaml`. `runs_on` and `events`
   apply only to `.github/workflows/fullsend.yaml`; `runner_image` applies to
   any of the three managed runner files. Declare only the keys the repository
   actually differs on:

   ```yaml
   # shim-policy.yaml
   - name: konflux-ci/example-repo
     file: .github/workflows/fullsend.yaml
     runs_on: ubuntu-26.04
     runner_image: ubuntu-26.04   # only when the agent caller differs
     events: [issue_comment]
   ```

3. Add the field to `expected-drift.yaml` with a reason. For the shim the field
   is the file path; it forgives every difference in that file. If you declared
   `runner_image` on `prioritize.yml` or the poller, add that file's field too —
   otherwise the gate reports the difference you meant to keep:

   ```yaml
   # expected-drift.yaml
   - name: konflux-ci/example-repo
     fields:
         - field: .github/workflows/fullsend.yaml
           reason: Runner is ubuntu-26.04 and events are narrowed to issue_comment.
   ```

4. Validate the declaration and its pair. Both must exit 0:

   ```
   python3 hack/check_shim_policy.py --manifest <manifest>
   python3 hack/check_expected_drift.py --manifest <manifest>
   ```

5. Validate the manifest as CI would, which runs the same two checks:

   ```
   skills/fullsend-fleet/fleet validate <manifest>
   ```

6. Review the bytes the declaration will produce, with `fleet preview` as
   described in [Preview an install](preview-an-install.md); its diff is the
   deliverable converge would write:

   ```
   skills/fullsend-fleet/fleet preview <manifest> <owner/repo>
   ```

   `hack/preview-change.py ...` shows the raw render; do not commit it
   for this repository, because the declaration is not applied there.

7. Converge the repository. The fix-up runs after install on the install
   branch:

   ```
   skills/fullsend-fleet/fleet converge <manifest> <owner/repo> <checkout>
   ```

   The fix-up prints every release event the declaration excludes before it
   drops it, and refuses a slot or event it cannot map.

## Check

- `check_shim_policy.py` and `check_expected_drift.py` exited 0.
- `fleet validate` exited 0.
- `skills/fullsend-fleet/fleet status <manifest>` reports the repository's
  declared fields in a note, not as a failure.
- The converge decision is `close` when the declaration is the only difference,
  or `leave-open` when a real change remains.

## Rollback

Remove the policy entry and its expected-drift declaration in one commit. The
next converge renders the release's default again and leaves the branch open;
merge it. A policy entry left without its declaration is enforcement the gate
reports as drift, and a declaration left without its policy is a silent revert
— remove them together.
