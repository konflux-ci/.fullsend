# Shim policy

Two things fullsend renders into a managed repository cannot be declared in the
fleet manifest: the GitHub runner image and the shim's event list. A repository
that deliberately keeps a different value declares it in `shim-policy.yaml`
beside its manifest, and the kept-drift fix-up applies it after
`fullsend repos install`:

```
repos install -> pins -> keep-drift -> merge
```

`expected-drift.yaml` records the resulting difference so the gate and the
nightly report treat it as structural. A validator keeps the two files paired.

## The two files are not the same

| file | says | read by |
|---|---|---|
| `shim-policy.yaml` | the values to put in the managed file | `hack/keep_drift.py` |
| `expected-drift.yaml` | which drift field to forgive | `hack/check_status.py`, `hack/drift_report.py` |

For one repository:

```yaml
# manifests/konflux-ci/integration/shim-policy.yaml
version: 1
repos:
    - name: konflux-ci/image-rbac-proxy
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
```

```yaml
# manifests/konflux-ci/integration/expected-drift.yaml
version: 1
repos:
    - name: konflux-ci/image-rbac-proxy
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: >-
              Runner is ubuntu-26.04; declared in shim-policy.yaml and enforced
              after install. The field covers the whole shim, so it also
              forgives a stale uses: ref there.
```

`field` is **not** a configuration key. It is the drift field name that
`fullsend repos status --json` reports. For scaffold and template files that
name is the file path (see `hack/check_expected_drift.py`). There is no
`runs_on` drift field, so the reporting layer can only forgive "drift in this
file"; the values to enforce live in `shim-policy.yaml`.

The pair invariant, checked in CI:

- every policy entry needs an expected-drift declaration for
  `.github/workflows/fullsend.yaml` for the same repository;
- every shim declaration needs a policy entry.

Enforcement without a declaration is drift the gate reports every night;
forgiveness without a policy is a silent revert.

## What the fix-up changes

`runs_on` sets the parameterised `runs-on:` slot the release fills from its
compiled default — the shim's `stop-fix` job.

`runner_image` sets the parameterised `runner_image:` slot(s) in the entry's
file. Each entry names exactly one managed file, and a repository may have one
entry per file, so a repository can hold a different image in its shim and its
prioritize caller. Declare only the keys the repository actually differs on; an
omitted key is left as the release renders it.

A template literal is not a parameterised slot: the fork stub's
`runs-on: ubuntu-latest` is upstream's value and is never rewritten.

`events` replaces the shim's top-level `on:` mapping with the declared events,
taking each event's block verbatim from the release, including its `types:`:

```yaml
# declared
events: [issue_comment]

# rendered after the fix-up
on:
  issue_comment:
    types: [created]
```

`issues`, `pull_request` and `pull_request_review` are dropped and named in the
output. The `types:` is not stored in the policy, so a release that adds a type
flows through without editing the declaration.

The fix-up also replaces a hand-merged dispatch `if:` with the release's
expression. It never preserves a hand-edited one.

### Where the CEL is

There is no CEL in `shim-policy.yaml`, and none in the shim's `on:` block. CEL
lives in the manifest's agent triggers:

```yaml
agents:
  - name: triage
    trigger: >-
      event.transition.kind == "comment_added"
      && event.transition.comment.command == "/fs-triage"
      && event.actor.kind == "human"
```

The shim's dispatch condition is GitHub-expression syntax from the release:

```yaml
if: >-
  ...
  && (github.event_name != 'issue_comment'
   || startsWith(github.event.comment.body, '/fs-'))
```

`events` only selects the subscription. Routing is untouched.

## Adding a repository

1. Add the repository to the **one** manifest that owns it.
2. Add its values to `shim-policy.yaml` beside that manifest, one entry per
   managed file.
3. Add the shim field to `expected-drift.yaml` beside it, with a reason.
4. Run both validators for the manifest.
5. Converge the repository; the fix-up runs on the install branch.

```yaml
# shim-policy.yaml
- name: konflux-ci/example-repo
  file: .github/workflows/fullsend.yaml
  runs_on: ubuntu-26.04
  runner_image: ubuntu-26.04   # only when the agent caller differs
  events: [issue_comment]
```

```yaml
# expected-drift.yaml
- name: konflux-ci/example-repo
  fields:
      - field: .github/workflows/fullsend.yaml
        reason: Runner is ubuntu-26.04 and events are narrowed to issue_comment.
```

## Commands

```bash
# apply one repository's declaration to an install checkout
hack/probes/keep-drift.sh <manifest> <owner/repo> <checkout>

# through the driver
skills/fullsend-fleet/fleet fixup <manifest> <owner/repo> <checkout>
skills/fullsend-fleet/fleet converge <manifest> <owner/repo> <checkout>

# check the declaration and its pair
python3 hack/check_shim_policy.py --manifest <manifest>
python3 hack/check_expected_drift.py --manifest <manifest>
```

`keep-drift.sh` exits 0 when it reaches a verdict (`close` or `leave-open`) and
2 when it cannot map the declaration. `fixup` reports the decision line:

```
fixup: repo=OWNER/REPO decision=close reason=nothing-to-deliver
fixup: repo=OWNER/REPO decision=leave-open reason=kept-differences
```

`keep-drift.sh` also prints its own line before exiting:

```
keep-drift: repo=OWNER/REPO decision=close reason=nothing-to-deliver
```

## The verdict

`close` means the install checkout's tree equals the **remote default branch's
current commit** after the declaration is applied. Nothing is written and the
pull request can be closed.

`leave-open` means something remains: a policy update, a pin change, an install
deletion, an untracked file or an unresolved conflict. Only the files the policy
changed are written, and nothing is deleted.

The fix-up refuses:

- a checkout whose `origin` does not name the requested repository;
- a remote default commit that is not fetched locally (fetch and rerun);
- a policy that is not paired or does not validate;
- a policy that names a file the pinned render does not produce, such as a
  Jira poller while polling is disabled;
- a probe installation that is not private, complete and operator-owned;
- a runner slot or event it cannot map.

`converge` additionally refuses a manifest that is not tracked in this
repository or is dirty, before it reads the release ref or builds.

## Validation

`hack/check_shim_policy.py` rejects:

- a repository the sibling manifest does not declare;
- a duplicate repository, or a pattern instead of one repository;
- a `runs_on` that is not one runner label;
- an `events` list that is empty or names a non-event;
- an entry that declares neither `runs_on` nor `events`;
- a policy without a shim declaration, or a shim declaration without a policy.

The `validate-manifest` CI job runs this check and
`check_expected_drift.py --manifest` for every manifest. The local driver's
`validate` runs the same checks.

## Operating notes

- **The waiver is per file.** Declaring `.github/workflows/fullsend.yaml` as
  expected drift forgives every difference in that file, including a stale
  `uses:` ref or a broken job. That is the accepted trade-off; the fix-up keeps
  the content current on the next converge. Pin agreement is KFLUXDP-1496.
- **Out-of-band updates.** Renovate is covered org-wide
  (`konflux-ci/renovate-config` disables updates for the four managed files).
  Dependabot is per repository and can still bump the fullsend `uses:` ref;
  KFLUXDP-1497 adds the ignore rules.
- **Probe trust.** The fix-up resolves one complete probe installation, requires
  a private (`0700`) directory and an executable binary, and runs that binary
  directly. `hack/probes/build.sh` creates its output directory private.
- **Checkout trust.** The checkout must carry an `origin` naming the same
  repository; `fixup` and `converge` check this before reading or writing.

## Current declarations

| manifest | repository | file | runs_on | runner_image | events |
|---|---|---|---|---|---|
| `build/` | build-service | `fullsend.yaml` | — | — | `issue_comment` |
| `build/` | image-controller | `fullsend.yaml` | — | — | `issue_comment` |
| `build/` | konflux-build-cli | `fullsend.yaml` | — | — | `issue_comment` |
| `integration/` | image-rbac-proxy | `fullsend.yaml` | 26.04 | — | — |
| `integration/` | integration-service | `fullsend.yaml` | 26.04 | — | — |
| `integration/` | konflux-clamav | `fullsend.yaml` | 26.04 | 26.04 | — |
| `integration/` | konflux-clamav | `prioritize.yml` | — | 24.04 | — |
| `release-team/` | release-service | `fullsend.yaml` | 26.04 | — | — |
| `vanguard/` | konflux-ci/konflux-ci | `fullsend.yaml` | 26.04 | 26.04 | — |
| `vanguard/` | konflux-ci/konflux-ci | `prioritize.yml` | — | 26.04 | — |

Five repositories hold `ubuntu-26.04` on `runs-on:`. `konflux-clamav` and
`konflux-ci/konflux-ci` also run their agent callers on 26.04 and declare
`runner_image` for the shim; their prioritize callers declare their own values
(24.04 for clamav, 26.04 for konflux-ci). Every other repository leaves
`runner_image:` at the release default (24.04). `build-service`,
`image-controller` and `konflux-build-cli` declare only the `issue_comment`
narrowing; `build-service` stays at 24.04.

## Why declarations, not snapshots

A snapshot of "what the repository has today" cannot survive a release that
adds a slot or a trigger. v0.58 adds `workflow_run` to the shim; preserving
today's block would drop it. A declared `events` list means "only this,
deliberately"; every other repository keeps whatever the release adds. The
`runs-on` slot, the `runner_image` slots and the surviving `types:` likewise
come from the release unless a repository declares them.

## Removing this mechanism

When fullsend can declare a runner image and an event selection per manifest
entry (fullsend-ai/fullsend#10015 and the event-template work), remove the
policy file, the fix-up and the expected-drift declarations in one change: the
manifest declares the values, the render produces them, and nothing needs
forgiving.
