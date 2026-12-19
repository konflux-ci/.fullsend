# hack: the operator helpers around the fleet programs

The programs live in their own directories — `config-renderer/`,
`manifest-validator/`, `release-facts/`, `fleetmanifest/` — and
[`../README.md`](../README.md) maps every file here. `hack/build-fullsend.sh`
builds the validator in a pinned release checkout beside the cosign-verified
CLI, and `hack/fleet.py` adds the renderer and the release facts to that same
cache entry; the programs that read a manifest do so through `fleetmanifest/`,
so none restates how one is loaded.

This file documents the three operator jobs the scripts here do.

## Lifecycle

| file | purpose | lifetime |
|---|---|---|
| `release-facts/main.go` | answer what the pinned release itself says: its per-repo install set, the bytes it renders for one path, its sandbox image, and the fields its manifest structs declare | **Stays** — it is how the driver reads the release instead of keeping a second copy of its rules. |
| `config-renderer/main.go` | render the bytes `install` would write, for repos it refuses to touch | **Transitional** — retired once every repo is adopted; `repos status --json` and `install --dry-run` cover the same ground afterwards. `fullsend-ai/.fullsend` has no equivalent. |
| `preview-change.py` | shows exactly what `repos install` would change for one repo, before a PR exists; `--write DIR` writes those bytes into a directory | **Stays** — the preview tool; preservation is the fix-up's job. |
| `keep_drift.py` | applies a repository's `shim-policy.yaml` declaration to the branch install opened; writes only the declared files that differ and deletes nothing | **Stays** until fullsend can declare the runner and the shim's events per entry. |
| `commit-message.py`, `standardize-commits.sh` | force the 72-column title/body and a `Signed-off-by` on commits we push | **Stays** — every PR `fullsend repos install` opens carries `chore: update fullsend per-repo installation` with no sign-off, which fails gitlint wherever it is enabled. Applies to future installs, not just this migration. |
| `update-harness-pins` (not written) | refresh `base: agents@<sha>#sha256=` in repo-owned harness files | **Deferred** — see `KFLUXDP-1448`; may not be needed at all if those files move into the manifest. |

## Previewing an install instead of accepting its PR

`repos install` opens its own PR, and that PR carries whatever the renderer
emits. `preview-change.py` shows those bytes for one repository:

```
./preview-change.py manifests/konflux-ci/integration/repos.yaml konflux-ci/clair-in-ci-db
./preview-change.py manifests/konflux-ci/integration/repos.yaml konflux-ci/clair-in-ci-db --write /tmp/w
```

The first form only diffs (nothing is written to the repo); the second leaves
the same bytes in `/tmp/w`. `--write` stages files only: a planned removal is
printed, not applied, so remove that path in the branch that takes the files.
This is the raw render: do not commit it for a repository that declares a
difference in `shim-policy.yaml`.

A repository that deliberately keeps a runner image or a narrower `on:` block
declares it in `shim-policy.yaml` beside its manifest, paired with the shim
field in the manifest's `expected-drift.yaml`; the fix-up applies the
declaration after install. Preview the declared result instead, adding
`--write DIR` to stage the files it would deliver:

```
skills/fullsend-fleet/fleet preview manifests/konflux-ci/vanguard/repos.yaml konflux-ci/konflux-ci
```

See [Holding a declared difference after
install](#holding-a-declared-difference-after-install).

## Holding a declared difference after install

`keep_drift.py <manifest> <owner/repo> <checkout>` is the converge path's
fix-up. It renders the managed set from the manifest's ref, applies the
repository's `shim-policy.yaml` entries (one per managed file) — the shim's
parameterised `runs-on:` slot takes `runs_on`, the `runner_image:` slots take
the optional `runner_image`, and the shim's `on:` keeps only the declared
`events` with the release's `types:` — and writes back only the declared files
that differ. A repository with no entry is left untouched, a template literal
is never rewritten, and a slot or event the render cannot map exits 2. It is
the module `hack/fleet.py` imports for the fix-up; see
[Shim policy](../docs/concepts/shim.md).

## Message standardising (`commit-message.py`, `standardize-commits.sh`)

Several repos run gitlint with the default 72-column title/body limit, and on
some (segment-bridge, integration-service) it is a required check. Converge
commits therefore use one shape:

```
chore(KFLUXDP-NNNN): converge to the v0.57.1 managed install

<body wrapped at 70 columns>

Assisted-by: Codex
Signed-off-by: Danny Baez <dbaez@redhat.com>
```

```
./standardize-commits.sh konflux-ci/segment-bridge fullsend/scaffold-install
./standardize-commits.sh konflux-ci/oras-container fullsend/scaffold-install KFLUXDP-1412
```

The key argument is only needed for installer-generated branches, whose commit
message is `chore: update fullsend per-repo installation` and names no ticket.

**The guard matters.** The script compares the commit tree and the commit count
relative to `origin/main` before and after the rewrite and refuses to push on a
mismatch, and it refuses if any line still exceeds 72 columns. A shallow clone
that is amended produces a *parentless* commit — no merge-base with `main`, so
GitHub cannot compute a diff and the PR silently becomes unmergeable. Always
clone full history before rewriting a commit; that failure cost us 19 branches
once.
