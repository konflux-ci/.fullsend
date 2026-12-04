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
| `.github/workflows/manifest-check.yml` | `manifest-overlap` and `validate-manifest (<manifest>)` on every pull request, reported as one `manifests-checked` check. No credential, so fork pull requests are checked the same way. |
| `MIGRATION.md` | The ordered plan for retiring the legacy org-config mode. |

## What runs, and when

- **On every pull request and merge queue entry:** `manifest-overlap` rejects a
  repository declared in two manifests, and `validate-manifest` parses each
  manifest with a validator built from that manifest's own `fullsend_ref`.
  Both are rolled up into `manifests-checked`, which is the name to require: the
  matrix gives each manifest its own `validate-manifest (...)` check, so
  requiring those by name would leave a manifest added later unrequired.
- **Nothing else yet.** There is no drift check, no nightly job and no apply
  workflow in this repository.

## Not here yet

The rest of the loop lands one ticket at a time. None of it is implied by what
is committed today:

| gap | ticket |
|---|---|
| `status-gate`: change-scoped drift check on a pull request | KFLUXDP-1461 |
| `Apply Manifest`: install on merge, opening pull requests in the targets | KFLUXDP-1462 |
| Nightly drift issues, one per repo, closed on converge | KFLUXDP-1463 |
| One fleet pin and one CLI per pipeline | KFLUXDP-1460 |
| Bump automation with release notes | KFLUXDP-1465 |
| Declared expected-drift beside a manifest | KFLUXDP-1468 |

## Converging a change

Until apply lands (KFLUXDP-1462), convergence is manual:

1. Merge the manifest pull request. Only shape and uniqueness are checked, so a
   merge does not mean the fleet matches the manifest.
2. Run `fullsend repos install -f manifests/konflux-ci/repos.yaml` locally, with
   a token that can write the targets, then `repos status` to confirm.
3. Scaffold changes arrive as pull requests in each managed repository and take
   effect when those merge.

The pin lives in each manifest (`github.fullsend_ref`). Bump it in a commit of
its own: every job builds its tooling from that ref, so a bad pin fails at
build time in this repository rather than in 50 downstream ones.
