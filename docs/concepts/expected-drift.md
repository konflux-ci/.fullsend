---
title: expected-drift
type: concept
description: Reporting-only forgiveness for a declared field, and why it is not a shim.
---

# expected-drift — declared drift that is reported, not failed

One job: explain what `expected-drift.yaml` forgives, what it does not do, and
how it stays paired with a shim.

## What the file says

`expected-drift.yaml` sits beside the manifest it qualifies. It names concrete
repositories that manifest declares, and for each one the drift fields a
reviewer has declared structural, each with a reason:

```yaml
version: 1
repos:
    - name: konflux-ci/image-rbac-proxy
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: >-
              Runner is ubuntu-26.04; declared in shim-policy.yaml and enforced
              after install.
```

`field` must equal the field `fullsend repos status --json` reports for that
repository. The names come from the pinned fullsend source, not from a guess: a
component name loses only its category prefix (`schedule:event-poll` becomes
`event-poll`, `var:FULLSEND_MINT_URL` becomes `FULLSEND_MINT_URL`); scaffold and
orphan paths and orphan variable names are used as they stand; and a few are
literal (`fullsend_ref`, `gitlab-webhook`, `gitlab-trigger-account`,
`protected-ref-pipeline`, `gitlab-role:<role>`, `gitlab-service-account:<id>`,
`vendored-assets`, `.fullsend/config.yaml`, `.fullsend/config.base.yaml`).

A near-miss never matches: a field the payload reports will never be forgiven,
and the file's own check does not catch that. It checks presence, duplicates
and reasons — it does not compare names against the fields the pinned release
emits, so a mistyped name passes validation while forgiving nothing. Verify
each declared field against the drift field the payload reports for that
repository: `fullsend repos status --json` lists the drift fields by name.

## What it changes

Nothing about the repository. It changes two verdicts:

- **The change-scoped gate.** `hack/check_status.py` reports a declared field in
  a note and never blocks on it. Drift on any other field still fails the
  change, and the problem line names only the undeclared fields. A change that
  is only formatting or comments is not drift at all.
- **The nightly report.** `hack/drift_report.py` treats a repository whose only
  drift is declared like a converged one: an open issue is closed. A mixed
  report still opens or updates the issue, lists only the undeclared fields, and
  names the declared ones in one line.

The manifest is still the declaration of record. `repos status` still sees the
difference; expected-drift only decides whether the gate and the report call it
structural.

## It is not a shim

A shim changes bytes: the fix-up applies `shim-policy.yaml` after install.
Expected drift changes only a verdict: it forgives a field in the gate and the
report, and never writes. What each file says and which tool reads it is in
[the shim](shim.md).

A difference that the fix-up *enforces* needs a declaration that *forgives* it,
which is why the two files are reviewed together. The validator
[`hack/check_shim_policy.py`](../../hack/check_shim_policy.py) enforces the pair
invariant in both directions:

- a policy entry for the shim without an expected-drift declaration for
  `.github/workflows/fullsend.yaml` is enforcement the gate will report as drift;
- a shim declaration without a policy entry is forgiveness with nothing
  enforcing it — a silent revert on the next install.

The same rule extends to the other managed runner files: a declaration on
`.github/workflows/fullsend-poll-jira.yml` or `.github/workflows/prioritize.yml`
needs a policy entry for that file.

The field is a whole-file waiver; what that means for a stale `uses:` ref or
a broken job is in [the shim](shim.md).

## The check over the file

`hack/check_expected_drift.py --manifest <manifest>` rejects:

- a project that manifest does not declare, or a pattern instead of one
  repository;
- the same project twice, or the same field twice for one project;
- a mapping key repeated in the YAML (PyYAML would otherwise keep the last);
- a field without a reason;
- a `version` other than `1`.

Exit 0 is clean, 1 problems, 2 could not check. No file beside the manifest is
"no declarations" and is clean; a file named explicitly and missing is 2, as is
a manifest that cannot be read. A declaration that cannot be checked is never a
quiet pass.

## Rules that keep it honest

- **No unreviewed allowlist.** A whole-repository or whole-field exemption
  anywhere else stays banned; a structural difference is stated per field, with
  a reason, beside the manifest and reviewed with it
  ([`MIGRATION.md`](../../MIGRATION.md)).
- **Same change.** A declaration that forgives a new difference lands in the
  same pull request as the change that creates it.
- **One home.** The values live in `shim-policy.yaml`; this file names the
  field and the reason, never the value.

## Check

Run from the repository root; a clean manifest exits 0, a problem exits 1 and
names the project and field:

```
python3 hack/check_expected_drift.py --manifest <manifest>
```
