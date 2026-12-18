# .fullsend

Fleet control plane for fullsend across `konflux-ci`.

This repository holds no agent configuration of its own. It holds the manifests
that declare which repositories fullsend manages, and the workflows that
validate them, report drift, and apply them when a human asks.

**Editing rule:** the only way to change what fullsend does to a repository is a
manifest edit here, reviewed as a pull request.

## Layout

| Path | What it holds |
|---|---|
| `manifests/konflux-ci/<team>/repos.yaml` | The repositories one team owns. A team edits its own file; no repository may be declared in two manifests. |
| `manifests/konflux-ci/repos.yaml` | The fleet staging ground: repositories no team owns yet, and ones whose owner is still being settled. |
| `manifests/konflux-ci/expected-drift.yaml` | Drift this manifest's reviewer has declared structural, per repository and field with a reason; one sits beside each manifest. A field not named here is reported normally. |
| `manifests/konflux-ci/<team>/shim-policy.yaml` | The job-level `runs-on`, optional `runner_image` and shim events a repository keeps where fullsend cannot express them yet, declared beside the manifest that owns it; each entry names one managed file. Read by the fix-up; each entry is paired with an `expected-drift.yaml` declaration for the shim. |
| `hack/build-fullsend.sh` | Builds `validate-manifest` from a release checkout (`--ref --without-cli`), which is what `hack/fleet.py` does beside the release's verified CLI and the renderer. Without `--ref` it builds the CLI and validator from a manifest's own `github.fullsend_ref`. |
| `hack/check_fleet_pin.py` | Fails a fleet whose manifests disagree on `github.fullsend_ref` (`agreement`), and a reusable-workflow reference whose rendered `# vX.Y.Z` comment or ref does not match the agreed tag. |
| `hack/check_expected_drift.py` | Checks the `expected-drift.yaml` beside a manifest: only concrete projects that manifest declares, each field once per project, every field with a reason. Exit 0 clean, 1 problems, 2 could not check. |
| `hack/check_shim_policy.py` | Checks the `shim-policy.yaml` beside a manifest: only concrete repositories that manifest declares, one runner label, real workflow events, and the pair invariant with `expected-drift.yaml`. Exit 0 clean, 1 problems, 2 could not check. |
| `hack/check_status.py` | Classifies one manifest change against a `repos status --json` payload: drift is judged per entry; repaired fields, and fields the classification function is given from a reviewed `expected-drift.yaml`, are reported rather than blocking; and an input it cannot judge exits 2. The job that supplies the payload is KFLUXDP-1472. |
| `hack/drift_report.py` | Decides the nightly drift issues for one manifest: one record per repository (`open`, `update`, `reopen`, `close`, `none`) plus the stable issue body, from a `repos status --json` payload and the existing issues. The decision function closes an open issue when drift is made only of fields a reviewed `expected-drift.yaml` declares, and lists only the undeclared fields in a mixed report. The job that acts on the records is KFLUXDP-1474. |
| `hack/manifest-validator/` | Copied into the pinned fullsend checkout and built as `cmd/validate-manifest`, so validation uses the installer's own rules. |
| `hack/fleetmanifest/` | The manifest loader both programs are built with, placed in the pinned checkout so neither restates how a manifest is read. |
| `hack/config-renderer/` | The renderer: `render`, `shim`, `template`, `poll`. Its preview, fix-up and commit helpers live in `hack/`. |
| `hack/release-facts/` | Answers what the pinned release says: `managed-paths`, `install-file`, `sandbox-image`, `schema-fields`. Built in the same checkout and cache entry as the validator and renderer. |
| `hack/README.md` | Those helpers: the preview, the kept-drift fix-up, the commit standardiser, and each one's lifetime. |
| `hack/plan_apply.py` | Plans which repositories a manifest change touches, from the base and head revisions: one record per repository with how it changed, or exit 2 when it cannot plan. The job that consumes the plan is KFLUXDP-1462. |
| `hack/review.py` | Classifies a fleet review: the axis from whether the diff moves `github.fullsend_ref`, and per repository `same` / `changes` / `breaks` / `could-not-check`, plus the pin-only `regression` / `repaired` / `both-fail`. An input to the classifier is two parsed manifest (and shim-policy) sets and two render sets, and the classifier reads no forge. `compose_comment` builds the pull-request comment from the `status-gate` artifact, the `fleet health` findings and the axis, so the comment path reads a forge and a network but still no clone. |
| `hack/rewrite_pins.py` | Moves the fullsend pins `repos install` does not write — a repo-owned workflow's `uses:` ref and its tag comment, an action step's `version:`, and the sandbox `image:` of a harness with no base — found in the files, never from a list. Harness `base:` pins are reported for `fullsend agent update`, never edited. A managed path is refused. Prints a unified diff; exit 0 nothing to do (or only base reports), 1 changed, 2 could not check. |
| `hack/keep_drift.py` | Renders the managed set from the manifest's `fullsend_ref` and applies a `shim-policy.yaml` entry after install: the parameterised `runs-on:` slot takes `runs_on`, every `runner_image:` slot takes the optional `runner_image`, and the shim's `on:` keeps the declared events with the release's `types:`. Writes only the declared files that differ from the checkout; deletes nothing. |
| `hack/fleet.py` | The shared local/CI driver for the operator loop. `skills/fullsend-fleet/` holds the `SKILL.md` and a shim that calls it. It does not replace the pull-request gate or the nightly report. |
| `.github/workflows/manifest-check.yml` | `fleet-pin` proves every manifest names the same `fullsend_ref` and produces one cosign-verified toolchain from it; `manifest-overlap` and `validate-manifest (<manifest>)` — which also check that manifest's expected drift and shim-policy pair — run on every pull request, reported as one `manifests-checked` check. Those need no credential, so fork pull requests are checked the same way. `fleet-review` posts one comment on a pull request that changes `manifests/`, on one named by a `workflow_dispatch`, or on one a maintainer's `/fleet-review` comment names: the table and verdict come from the `status-gate` artifact, `fleet health` adds the unmanaged-file findings, and the axis shapes the lead. It never asks `repos status` a second time; it is advisory, holds only the workflow token, and is skipped on a fork pull request event. `status-gate` runs `repos status` once for each changed manifest, judges the payload with `hack/fleet.py status` on a token minted from the read-only gate app, fails on a fail verdict or a could-not-check, and publishes the table, the payload and both revisions as the `status-gate` artifact. A fork pull request cannot mint that token, so it fails this check rather than passing it unchecked. |
| `docs/shim-policy.md` | How a repository declares a job-level `runs-on` or shim event list that fullsend cannot express yet, how the fix-up applies it after install, and how the expected-drift declaration pairs with it. |
| `MIGRATION.md` | The ordered plan for retiring the legacy org-config mode. |

## What runs, and when

- **On every pull request and merge queue entry:** `fleet-pin` proves every
  manifest declares the same `github.fullsend_ref`, then produces that ref's
  toolchain exactly once from the first manifest in sorted order:
  `hack/fleet.py` downloads the release's `fullsend` archive, verifies its
  checksums against the release workflow's cosign signature, and builds
  the validator and the renderer from the same commit. Every job that runs
  the CLI downloads that one artifact, so both sides of a comparison can never
  be different programs.
- `manifest-overlap` rejects a repository declared in two manifests.
- `validate-manifest` parses each manifest with the shared validator. The same
  job checks the manifest's `expected-drift.yaml` and `shim-policy.yaml`,
  including the rule that the two must name the same repositories for the shim.
- `fleet-pin` also checks the rendered `# vX.Y.Z` comment on every reusable
  workflow reference in `.github/` against the agreed ref, so a hand-edited ref
  that no longer matches its tag fails.
- `fleet-review` posts one comment, updated in place when a rebase moves the
  head. It reads the table from the `status-gate` artifact instead of running
  `repos status` a second time, runs `fleet health` for the repositories the
  change declares, and shapes the lead by the axis: a pin bump leads with what
  the release changes per repository, a config edit with what the edit
  re-renders. It is advisory: a repository the gate could not check and a
  health finding are reported in the comment, never a failed check, and a
  missing artifact is a sentence rather than a second query. It runs on a
  same-repository pull request whose diff touches `manifests/`, and on a
  `workflow_dispatch` or a `/fleet-review` comment from an owner, member or
  collaborator that names an open pull request. Nothing is built from the pull
  request -- its manifests are read as data only -- so pull-request code never
  runs with this job's write token. When a head no longer changes
  `manifests/`, it updates any existing review to say so instead of leaving a
  stale verdict. A comment that is not that command skips the review, and a
  bot's comment is ignored so the posted review cannot trigger another.
  The gate only sees a changed manifest on a run of the change itself, so a
  dispatch from the default branch has no artifact to read: dispatch the pull
  request's own branch when you want the table.
- `status-gate` answers "does the live fleet match the entries this change
  touches". For each manifest the pull request changes it runs
  `fullsend repos status --json` once, on a token minted from the read-only
  gate app (`FULLSEND_GATE_APP_ID`, `FULLSEND_GATE_PRIVATE_KEY`), and hands
  the payload to `hack/fleet.py status`, which judges drift per entry: a
  changed entry that drifts fails, fields a reviewed `expected-drift.yaml`
  declares are reported, and an input it cannot judge exits 2. A fail verdict
  or a could-not-check — a missing credential included — fails the job. It
  publishes the rendered table, the raw payload and both revisions as the
  `status-gate` artifact, so the review comment reads them instead of asking
  the fleet again. A fork pull request has no secret to mint that token from,
  so it fails this check rather than passing it unchecked.
- All of it is rolled up into `manifests-checked`, which is the name to require:
  the matrix gives each manifest its own `validate-manifest (...)` check, so
  requiring those by name would leave a manifest added later unrequired.
- **Nothing else yet.** There is no nightly job and no apply workflow in this
  repository.

## Not here yet

The rest of the loop lands one ticket at a time. None of it is implied by what
is committed today:

| gap | ticket |
|---|---|
| `Apply Manifest`: install on merge, opening pull requests in the targets | KFLUXDP-1462 |
| Nightly drift issues, one per repo, closed on converge | KFLUXDP-1463 |
| Bump automation with release notes | KFLUXDP-1465 |

## Converging a change

To run the loop locally — `validate`, `status`, `plan`, `apply`, `drift`,
`bump-review`, `pins`, `converge`, `fixup`, `preview`, `review`, `health` —
use the skill at
[`skills/fullsend-fleet/SKILL.md`](skills/fullsend-fleet/SKILL.md). It wraps
the `hack/` tools with your own token and gives the verdicts CI would. It does
not replace the pull-request gate or the nightly report.

Until apply lands (KFLUXDP-1462), convergence is manual:

1. Merge the manifest pull request. Shape, uniqueness and the drift of the
   entries it changes are checked, so a merge does not mean the fleet matches
   the manifest: an entry it does not touch may still drift.
2. Run `fullsend repos install -f <the manifest that declares the repositories
   you changed>` locally, with a token that can write the targets.
3. Scaffold changes arrive as pull requests in each managed repository. On
   each branch install opened, run
   `hack/keep_drift.py <manifest> <owner/repo> <checkout>` (it
   renders with the pinned toolchain's verified renderer) before
   merging, so a declared runner or event difference is applied instead of
   reverted. Then `repos status -f <the same manifest>` to confirm.
4. The pull requests take effect when they merge.

Every manifest's `github.fullsend_ref` names the release the fleet runs, and
`validate`'s `pin-agreement` rule requires all of them to be equal. Bumping the
fleet is the same line in each manifest, in a commit of its own: a partial bump
fails `pin-agreement` instead of splitting the fleet across two CLIs. The
pipeline proves agreement, then builds that one binary once, so a ref that does
not resolve to a release commit fails at build time in this repository rather
than in 50 downstream ones.
