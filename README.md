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
| `manifests/konflux-ci/repos.yaml` | Declared repositories for the org. The only place fleet configuration is edited. |
| `hack/build-fullsend.sh` | Builds the `fullsend` CLI and `validate-manifest` from the manifest's own `github.fullsend_ref`. |
| `hack/manifest-validator/` | Copied into the pinned fullsend checkout and built as `cmd/fleet-manifest-validate`, so validation uses the installer's own rules. |
| `.github/workflows/manifest-check.yml` | Required `validate` job; `status-gate` fails the merge on drift. |
| `.github/workflows/drift-report.yml` | Nightly read-only status, maintained as one `fullsend-drift` issue per org. |
| `.github/workflows/apply.yml` | Human-triggered convergence. Previews by default, never uses `--direct`. |
| `MIGRATION.md` | The ordered plan for retiring the legacy org-config mode. |

## What runs, and when

- **On every PR and merge queue entry:** the manifest is validated with the
  pinned CLI, and `repos status` runs against the org. Any drift fails the
  merge. Fork PRs get validation only, because they cannot read the App key.
- **Nightly:** `repos status` per org, written into one `fullsend-drift` issue
  per org. The job never converges anything.
- **On demand:** `Apply Manifest` converges one org. `dry_run` defaults to
  `true`; setting it to `false` requires approval on the
  `fullsend-apply-<org>` environment.

## Converging a change

1. Merge the manifest PR. Its `status-gate` must be green, which means the
   fleet is already converged with the *old* manifest.
2. Run **Apply Manifest** for that org with `dry_run: true` and read the log.
3. Re-run with `dry_run: false`. Scaffold changes arrive as pull requests in
   each managed repository and take effect when those merge.

The pin lives in each manifest (`github.fullsend_ref`). Bump it in a commit of
its own: every job builds its tooling from that ref, so a bad pin fails at
build time in this repository rather than in 50 downstream ones.
