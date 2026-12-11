# Retiring the legacy org-config mode

This repository used to be an *org-configuration* repo: `config.yaml`, an
org-level `dispatch.yml`, per-stage workflow shims, and `templates/`. That mode
is removed from fullsend (per-org installation is gone; `repos migrate` was
removed with it). Converting means standing up the manifest plane above and
decommissioning the old one, in this order.

> **Where this stands.** The manifest plane landed with validation only: overlap
> and `validate-manifest` run on every pull request. The drift check, the nightly
> report and the apply workflow are not in the repository yet — they are tracked
> as KFLUXDP-1461, KFLUXDP-1463 and KFLUXDP-1462 under KFLUXDP-1459. Where this
> document names one of those, it describes the target, and the ticket is the
> source of truth for how it works.

## 0. Prerequisites

- **A GitHub App** installed on `konflux-ci`, with repository permissions
  Contents, Workflows, Pull requests, Secrets, Variables (read and write) and
  Metadata (read). Actions/Issues write only if the drift job runs as that App.
- Repo variable `KONFLUX_CI_SYNC_APP_ID` and repo secret
  `KONFLUX_CI_SYNC_PRIVATE_KEY`. Use a second, read-only credential for the gate
  if the org forbids one App doing both.
- Environment `fullsend-apply-konflux-ci` with required reviewers.
- Branch protection on `main` here: require `manifest-overlap`, the
  `validate-manifest (<manifest>)` jobs and the matching `status-gate` jobs.
  Keep the `status-gate` jobs advisory until the last repo adopts — see step 2.

`redhat-appstudio` is out of scope for this repo: it has its own `.fullsend`
repo, which will be moved to the same layout separately.

## 1. Adopt the installed configurations (the real blocker)

50 repositories already run the per-repo shim but their `.fullsend/config.yaml`
was authored before the ADR-0122 ownership marker existed. `repos install` and
`repos status` refuse to manage a markerless overlay, so declaring them in the
manifest today makes every status check and every apply fail.

For each repository:

1. Run `fullsend repos status -f manifests/<org>/repos.yaml` and read the
   per-repository adoption guidance: the proposed manifest `config:` block and
   the setting-level difference.
2. Put any non-default setting the hand-authored file carries (`kill_switch`,
   `roles`, `allowed_remote_resources`, `runtime`) into that repo's manifest
   entry, so the rendered file reproduces it.
3. Land the adoption PR in the repository that replaces `.fullsend/config.yaml`
   with the rendered, marker-carrying file.

Do this before step 2, and verify with `repos status`.

## 2. Stand up the manifest plane

The gate blocks any merge whose manifest does not match reality, so the
control plane cannot land with all entries at once. Land it in two moves:

1. Merge the workflows with `manifests/<org>/repos.yaml` listing only the
   repositories that already report clean, and do not yet mark `status-gate`
   as a required check.
2. Add the remaining entries in batches as step 1 adopts them, then make
   `status-gate` required.

Then run **Apply Manifest** with `dry_run: true` for `konflux-ci` and read
every repository's result before running it for real.

## 3. Retire the three org-shim repositories

`caching`, `qe-tools`, and this repository still carry the org shim. `qe-tools`
is not listed in `config.yaml` and its runs are currently failing.

- `caching` and `qe-tools`: converge them from the manifest, then remove the
  org shim workflow once the per-repo shim is on the default branch.
- this repository itself: converged as an ordinary managed entry if you want
  fullsend to run on the control plane; otherwise leave it out of the manifest.

## 4. Delete the legacy plane — in this order

Deletion order matters: `dispatch.yml` reads `config.yaml` under
`set -euo pipefail` with no missing-file guard, so removing the file first
breaks the repositories still using the org shim.

1. `.github/workflows/{code,fix,review,triage,retro,prioritize}.yml`
2. `.github/workflows/prioritize-scheduler.yml`
3. `.github/workflows/repo-maintenance.yml` — already broken; it calls
   `scripts/reconcile-repos.sh`, which no longer exists in this repository.
4. `.github/workflows/dispatch.yml` — last of the workflows, after no
   repository points at it.
5. `config.yaml`, `templates/shim-*.yaml`, `customized/`, `plugins/`.

## 5. What this does not do

- **Team manifests are authoritative for the repos they list.** Layout is
  `manifests/konflux-ci/repos.yaml` (fleet) plus
  `manifests/konflux-ci/<team>/repos.yaml` per team. A team edits its own file
  and submits PRs against it; `fullsend repos install -f <file>` and
  `repos status -f <file>` treat the file they are given as the whole truth, so
  **a repo must be declared in exactly one manifest**. `hack/check-manifest-overlap.sh`
  enforces that in `manifest-check`.

  The fleet manifest is a staging ground: it holds every repo while the fleet is
  upgraded to a common baseline, and repos move out of it into a team manifest
  once that team takes over the file. Deleting an entry from the fleet manifest
  and adding it to the team manifest is one change, not two.
- **No unreviewed drift allowlist.** An allowlist that silences drift stays
  banned. A difference that is structural for a repository's role is stated
  per field, with a reason, in the `expected-drift.yaml` beside its manifest,
  and reviewed with that manifest — not by exempting the repository or the
  field anywhere else.
- **Differences install cannot express are declared and enforced.** A
  repository that keeps a different runner image, or a narrower shim `on:`
  block, declares it in `shim-policy.yaml` beside its manifest.
  `hack/check_shim_policy.py` keeps that declaration paired with
  `expected-drift.yaml` in CI, and `hack/probes/keep-drift.sh` applies it after
  install. See
  [ADR 0001](docs/adr/0001-hold-declared-shim-differences.md).

## 6. Jira polling on `konflux-ci/konflux-ui`

`github setup` cannot enable this (no Jira flags, no poll caller in its file set), so
konflux-ui becomes the one manifest-managed repo. Replace its `config:` block with this,
filling in the site and project key, then run
`fullsend repos install -f manifests/konflux-ci/repos.yaml konflux-ci/konflux-ui --jira-token "$FULLSEND_JIRA_TOKEN"`:

```yaml
      config:
        version: '1'
        roles: [fullsend, triage, coder, fix, review, prioritize]
        agents: [ ...unchanged... ]
        allowed_remote_resources: [ ...unchanged... ]
        tracker:
          jira:
            base_url: https://<site>.atlassian.net
            project: <PROJECTKEY>
            poll:
              enabled: true
        authorization:
          - provider: jira
            labels: project_roles
        artifacts:
          by_source:
            jira: metadata
```

Three things this changes, deliberately:

- `tracker.jira` replaces `tracker.github`: konflux-ui loses its GitHub cross-repo create
  targets (`konflux-ci/konflux-ui`, `fullsend-ai/fullsend`) and its default `fullsend issues`
  backend. At most one provider is allowed.
- `authorization:` is top-level, not nested under `tracker.jira` (which rejects it).
- The `agents:` CEL triggers do not drive polling: polling reads harness `trigger:` only, so
  the triage/code harnesses must carry a Jira trigger for anything to dispatch.

Credentials are repo secrets `FULLSEND_JIRA_TOKEN` (+ `FULLSEND_JIRA_EMAIL` for a bot-account
token), belonging to a dedicated non-human Jira account. The poller needs Browse Projects,
Edit Issues, Add Comments, Edit Own Comments, plus Administer Projects for the
`labels: project_roles` rule above.

## Phase 2 (follow-up): repo-owned harness overlays

Three repositories own a `.fullsend/harness/` file today — `konflux-ui`
(triage, code, review), `konflux-clamav` and `renovate-log-analyzer` (review).
Each is an overlay: a `base: https://raw.githubusercontent.com/fullsend-ai/agents/<sha>/harness/<stage>.yaml#sha256=…`
line plus the team's own settings (`REVIEW_SKIP_AUTHORS`, `JIRA_*_TRANSITION`,
`CODE_ALLOWED_TARGET_BRANCHES`, a `when:` overlay for Jira events).

`fullsend repos install` never writes `.fullsend/harness/`, so those base pins
are invisible to the manifest and have to be refreshed by hand on every agents
release. That is what `hack/probes/` exists to make survivable, not what it
solves.

Two ways to retire the maintenance, in increasing order of ambition:

1. **Move the overlay content into the manifest.** ADR 0162 allows an
   `agents:` entry to carry a `harness:` block as a child layer, e.g.
   `harness: {env: {runner: {REVIEW_SKIP_AUTHORS: app/red-hat-konflux}}}`.
   The manifest would then own the customisation and the repo file would keep
   only its `base:` line.
2. **Drop the repo file entirely.** Without a repo-owned file the entry composes
   on the agent's default harness, whose version follows the pinned
   `fullsend_ref` instead of a hand-maintained agents SHA. If that holds, the
   digests disappear and this matches `fullsend-ai/.fullsend`, which carries no
   base digests at all.

ADR 0162 explicitly rejects `base:` inside the manifest's `harness:` block
("the entry's source names the harness the block builds on"), so option 2 is
the only one that removes the pins rather than relocating them.

Before choosing: render a scratch manifest entry with option 2 for one repo and
diff it against the file committed today, to confirm the default harness
resolves to the same content at `github.fullsend_ref`. Until then, sequence any
agents bump per release with
`hack/probes/`-style tooling and keep the digests in the PR body so the change
is reviewable.
