---
title: managed-set
type: concept
description: What fullsend repos install writes into a repository, and what it leaves to the repository.
---

# managed-set — what install writes, and what it leaves alone

One job: draw the line between the files and repository state fullsend owns
and everything the repository keeps.

## The manifest is the whole truth for its repositories

`fullsend repos install -f <manifest>` and `fullsend repos status -f
<manifest>` treat the file they are given as the complete declaration for the
repositories it names. Nothing outside that file is consulted for them, so a
repository declared in two manifests gets two opinions and one install reverts
the other. [`hack/check-manifest-overlap.sh`](../../hack/check-manifest-overlap.sh)
rejects that in CI.

The installer also **rewrites the manifest it is given** while recording
install defaults, even when nothing else changes. That is why the driver
refuses a dirty manifest and rechecks it between the dry run and the real
install ([the driver](driver.md)).

## Files install renders

The managed paths are reported by the pinned release itself, never from a
table in this repository: [`hack/release-facts/main.go`](../../hack/release-facts/main.go)
(`release-facts managed-paths`) answers from the release's own scaffold —
`CollectPerRepoInstallFiles`, plus the `.fullsend/config.yaml` that install
renders from the manifest — and the preview, the fix-up and the pin rewriter
ask it instead of restating it. A release that adds or drops a managed path
changes the answer without a change here.

At the current scaffold the destinations are:

| release template | install path |
|---|---|
| `templates/shim-per-repo.yaml` | `.github/workflows/fullsend.yaml` |
| `templates/fork-pr-per-repo.yaml` | `.github/workflows/fullsend-fork-pr.yaml` |
| `templates/jira-poll-per-repo.yaml` | `.github/workflows/fullsend-poll-jira.yml` |
| thin callers (`# fullsend-stage:`) | the same path under `.github/workflows/` |
| — | `.fullsend/config.yaml` |

The Jira poller is conditional: it is rendered while the entry's
`tracker.jira.poll.enabled` is true, left alone when the existing file carries
the poller marker, and removed only when the file is the release's. That
deletion is install's: the fix-up deletes nothing, so `fleet preview` reports
it as `removal-to-deliver` rather than applying it.

**Ownership is a marker, not a path.** A file at a managed path is rewritten
only when it carries the release's marker: the `managed by 'fullsend repos'`
header in `.fullsend/config.yaml`, the two-line `managed by fullsend` /
`Upstream:` header in a workflow, or `# fullsend-component: jira-poll` in the
poller. A markerless file at that path is the repository's; install does not
rewrite or delete it. This is why adopting a repository whose
`.fullsend/config.yaml` predates the marker is a real blocker rather than a
re-render ([`MIGRATION.md`](../../MIGRATION.md), step 1).

## Repository state that is not a file

Install writes repository variables and secrets as well as files — for example
the `FULLSEND_MINT_URL` variable from the manifest's `github.mint_url`, and the
Jira poller's `FULLSEND_JIRA_TOKEN` (and optional `FULLSEND_JIRA_EMAIL` or
client credentials). Those writes are not part of any file diff, so a
converged file tree does not by itself prove the state converged. A drift field
may name them (`var:FULLSEND_MINT_URL`, `schedule:event-poll`); see
[expected drift](expected-drift.md).

The inference values are written the same way: `FULLSEND_GCP_PROJECT_ID` and
`FULLSEND_GCP_WIF_PROVIDER` come from the entry's `config.inference` or from
secrets that already exist. The WIF pool and provider and the repository's mint
enrollment are provisioned separately — `fullsend inference provision` and
`fullsend mint enroll` — and the driver runs neither
([Adopt a repository](../runbooks/adopt-a-repository.md), step 3).

## What install does not write

These stay the repository's, and a release bump does not move them:

- **The repository's own files.** Any `uses:` ref in a repo-owned workflow, a
  step's `with.version`, and the sandbox `image:` of a harness with no `base:`
  are moved by [`hack/rewrite_pins.py`](../../hack/rewrite_pins.py), through the
  driver's `pins` command — never by install.
- **Harness overlays.** `.fullsend/harness/` files are not rendered. A harness
  with a `base: <agents-ref>#sha256=<digest>` is moved by
  `fullsend agent update`, which re-points the ref and recomputes the digest;
  the rewriter deliberately only reports those lines.
- **Anything the manifest does not declare.** Files outside the release's
  scaffold, and files at a managed path without the marker.

## Why the line is drawn there

Install has to be able to re-render its own files on every run without
destroying a team's work. A path it owns is therefore marker-checked; a path it
does not own is only reported, so a pin that install cannot move is visible
instead of silently reverted. The two mechanisms that move the rest are
[`pins`](../runbooks/bump-the-cli.md) and [`fullsend agent
update`](../../skills/fullsend-fleet/SKILL.md).

## Check

`release-facts managed-paths` reports the paths; the preview renders them:

```
hack/preview-change.py <manifest> <owner/repo>
```

Every path the preview reports as `would-be-installed` is in the managed set;
every `left alone` is markerless and therefore the repository's.
