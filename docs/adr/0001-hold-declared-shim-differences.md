# ADR 0001 — Declare the shim differences fullsend cannot express, and enforce them after install

Date: 2026-12-11
Status: Accepted
Ticket: KFLUXDP-1479

## Context

`fullsend repos install` renders every managed file from the manifest. Two
things those files carry cannot be expressed in a manifest today:

- **the runner.** `config.DefaultGHRunner` is compiled in (`ubuntu-24.04`) —
  fullsend-ai/fullsend#10015. The shim renders it twice (`runner_image:`, and
  `runs-on:` on the `stop-fix` job), the Jira poll caller renders it twice, and
  the thin prioritize caller renders it once.
- **the event list.** The shim's `on:` block is template-owned. There is no
  manifest field for it.

Renovate's `github-runner` datasource bumped `runs-on` to `ubuntu-26.04` in
five repositories — `image-rbac-proxy`, `integration-service`,
`konflux-clamav`, `release-service` and `konflux-ci/konflux-ci` — and the
decision is to keep it: it works, and we do not go back. `build-service` is
declared at 26.04 by the same decision even though its shim currently shows
24.04. Separately, `build-service`, `image-controller` and
`konflux-build-cli` narrowed the shim's `on:` block to `issue_comment` only,
by hand ("disable fullsend automatic actions"). `build-service` is in both
lists.

`konflux-ci/renovate-config` stops further runner bumps by disabling updates
for the managed workflow files. It does nothing about `install`, which
re-renders the files and therefore reverts both differences on every converge.

Two constraints rule out the obvious shortcuts:

- **`install` must keep running.** It is the only writer of `FULLSEND_*`
  variables and secrets, and the only thing that creates files a release adds
  (v0.58.0 adds `.github/workflows/fullsend-fork-pr.yaml`). Taking these
  repositories out of the fleet to protect a few lines would cost them
  variable, secret and scaffold updates.
- **`expected-drift.yaml` does not preserve anything.** It is reporting policy;
  no converge reads it. Declaring the difference silences the gate and the
  nightly report, and `install` reverts the value anyway.

A further fact decides the mechanism. Snapshotting "whatever the repository has
today" cannot survive a release that adds something: v0.58.0 adds
`workflow_run: {workflows: [fullsend-fork-pr]}` to the shim, and a snapshot
fix-up would drop it. The difference must be derived from the pinned release,
not copied from the repository.

## Decision

1. **Keep the differences.** `runs-on: ubuntu-26.04` where it was bumped;
   `issue_comment`-only where a team chose it.
2. **Install keeps running for these repositories**, exactly as for every
   other one. The fix-up comes after it, on the same branch.
3. **The differences are declared, not snapshotted.** A `shim-policy.yaml`
   beside the manifest that declares the repository says what it is meant to
   run where the manifest cannot say it:

   ```yaml
   version: 1
   repos:
       - name: konflux-ci/build-service
         runs_on: ubuntu-26.04
         events: [issue_comment]
       - name: konflux-ci/image-controller
         events: [issue_comment]
   ```

   `shim-policy.yaml` is read only by the fix-up. `expected-drift.yaml` keeps
   its single meaning — what to forgive — so one file says what to enforce and
   the other says what to report. `hack/check_shim_policy.py` enforces the
   pair invariant in CI: every policy entry needs an expected-drift
   declaration for `.github/workflows/fullsend.yaml`, and every such
   declaration needs a policy entry.
4. **The fix-up rewrites exactly what a declaration names, and nothing else.**
   `runs_on` names every runner slot the release parameterises: both of the
   shim's, both of the Jira poll caller's, and the prioritize caller's. `events`
   names the shim's `on:` mapping, which is literal template text. Anything no
   declaration names is left as the release wrote it — which is why the fork
   stub keeps its `ubuntu-latest`.

   ```
   hack/probes/keep-drift.sh <manifest> <owner/repo> <checkout-of-the-install-branch>
   ```

   The shell wrapper calls `hack/keep_drift.py`, which renders the managed set
   from the pin through `fullsend_ownership` and the preview engine, applies
   the declaration, writes back only the files the policy changed, prints
   them, and deletes nothing. A repository with no policy entry is left alone.
   A slot or event the render cannot map is exit 2. A release event the
   declaration excludes is named in the output before it is dropped, so a
   release that adds a trigger does not lose it silently. The fix-up also
   replaces a hand-merged dispatch `if:` with the release's expression,
   because it writes the release's shim; it never preserves a hand-edited one.
5. **`expected-drift.yaml` declares the resulting difference**, so the gate and
   the nightly report treat it as structural rather than as a defect.
6. **Ask upstream for the fields** — a per-entry runner and an event selection
   — with this ADR as the rationale. When they land, delete the policy file,
   the fix-up and the declarations in one change.

## How the pieces relate, because they are easy to conflate

| piece | what it acts on | what it does | when |
|---|---|---|---|
| `preview-change.py --keep-* --write` | the managed files | renders from the pin, preserves what the repository has | when **you** author the pull request |
| `shim-policy.yaml` + `keep_drift.py` | the managed files the policy touches | renders from the pin, applies the **declared** values, writes back what changed | on the converge path, after install, before merge |
| `pins` (KFLUXDP-1482) | files install does **not** own | rewrites old fullsend pins to the release | after install, on the same branch |
| `expected-drift.yaml` | nothing | declares a difference structural so it stops being reported | whenever a repository is meant to differ |

Failure modes this table exists to prevent:

- **Declaring without fixing up** is a silent revert: the report goes quiet,
  `install` rewrites the file, nothing says so.
- **Fixing up after the merge** preserves the revert: the fix-up compares the
  install checkout's tree with the remote default branch's current commit, so
  a fix-up run against a merged branch keeps the wrong value and reports
  success.
- **Rewriting anything a declaration does not name** is a fork of upstream, not
  a fix-up: the fork stub's `ubuntu-latest` stays because no declaration names
  it, and neither does anything else we did not ask for.
- **Snapshotting instead of declaring** drops what a release adds: a new
  trigger, a new runner slot in a new file, and the declaration hides it.
  Deriving the runner slots and the surviving `types:` from the render is what
  makes a release's additions visible.

## Consequences

- Eight repositories need one command per converge: six runner entries, three
  events, `build-service` in both. It is visible: the fix-up runs on the
  install branch, in the same pull request. The declarations live beside their
  team manifests: `build/` (three), `integration/` (three), `release-team/`
  (one) and `vanguard/` (one) at the time of this decision.
- The fix-up is not literally one file. It writes whichever managed files the
  policy changed — the shim always; the Jira poller too, when polling is on;
  the prioritize caller too, because it renders its own `runner_image:` slot.
  Without that, a repository would run 26.04 in some jobs and 24.04 in others.
- The expected-drift declaration covers the whole
  `.github/workflows/fullsend.yaml`, so it also forgives a stale `uses:` ref or
  a broken job in that file. Accepted, because the alternative is a revert
  nobody notices; the policy file is what keeps the content itself current.
- A repository whose policy excludes `workflow_run` keeps an **inert fork
  stub** once a release couples the stub to that trigger: install creates the
  stub unconditionally, and nothing consumes it. That is upstream's coupling,
  recorded here rather than worked around — we do not delete files to tidy it.
- The fork stub renders `runs-on: ubuntu-latest`, hard-coded in the upstream
  template. **We do not touch it.** It is not a parameterised slot, so the
  policy does not apply, and the fix-up leaves the file byte-identical to the
  render. If it should ever follow the fleet's runner, that is an upstream
  change to the template, not something this repository edits around.
- When both upstream fields land, the policy file, the fix-up and the
  declarations all go in one change: the manifest declares the values, the
  render produces them, and nothing needs forgiving.

## Verification

- `hack/check_shim_policy.py` runs in the `validate-manifest` matrix beside
  `hack/check_expected_drift.py --manifest` for every manifest, and the local
  driver's `validate` runs the same check.
- Applying the policies to the v0.57.1 render was compared with the eight
  repositories' default branches (one row entry each; `build-service` carries
  both kinds of difference). `konflux-clamav` and `konflux-ci/konflux-ci` matched byte-for-byte
  (the latter including its `prioritize.yml`); `image-rbac-proxy` and
  `integration-service` differed only in `runner_image:`; `release-service`
  also differed in its `uses:` ref because it currently carries v0.58.0; the
  three comment-only repositories differed in the release's dispatch
  expression, not in their `on:` block.
- The fix-up resolves one complete probe installation and refuses a directory
  that is not private (`0700`), or a `probes` binary or revision record that is
  foreign-owned, symlinked, or writable by another user; the binary must be
  executable. Every render call runs that binary directly, never a wrapper
  script, so a shared `/tmp/bin` cannot run another user's code on the converge
  path.
- The close verdict resolves the remote default commit and refuses when that
  commit is not fetched, so a stale local tracking ref cannot close a request.
  Restored default bytes are not a change: the verdict compares the tree, not
  the install commit, and only untracked or unmerged files keep it open.
- Scanning every declared repository found no other managed runner or event
  difference. `qe-tools` carries `ubuntu-latest` in an unmanaged legacy shim,
  which install never rewrites; `konflux-operator-tasks` is ahead of the pin
  (v0.58.0, with `workflow_run`), which the v0.57.1 fix-up cannot map.
- The release's normalized dispatch expression is the v0.57.1 shim's: the
  `pull_request_target` test becomes `pull_request`, the same-repo clause
  `github.event.pull_request.head.repo.id == github.repository_id` is added,
  and the `fullsend/scaffold-install` and `/fs-` clauses are kept. The
  hand-merged expression used `pull_request_target` and omitted the same-repo
  clause.
- Narrowing `on:` to `issue_comment` leaves no bot filter in the shim's
  dispatch `if:`; the pinned `reusable-dispatch.yml` filters
  `github.event.comment.user.type != "Bot"` on every `issue_comment` route
  before a stage runs (v0.57.1, the `case "${EVENT_NAME}"` block). The
  `stop-fix` job keeps its own `comment.user.type != 'Bot'` guard in the
  render.

## Alternatives rejected

- **Revert to 24.04 and restore the full `on:` block.** Contradicts a working
  configuration and an explicit instruction.
- **Skip install for those repositories.** Protects a few lines, loses
  variable, secret and scaffold updates — including new files a release adds.
- **Declare only, without the fix-up.** The declaration does not survive a
  converge.
- **Snapshot the repository's current values.** Cannot survive a release that
  adds a trigger or a runner slot.
- **Put the declarations in `expected-drift.yaml`.** It would turn a reporting
  policy into something that drives rendering, and the "declaring does not
  preserve" rule would become false.
