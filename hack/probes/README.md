# Fleet tooling for the per-repo install migration

Small, offline helpers used to produce and validate the bytes that
`fullsend repos install` writes, plus the guard that keeps rewritten branches
sane. Nothing here is part of the shipped scaffold.

## Lifecycle

| file | purpose | lifetime |
|---|---|---|
| `main.go`, `build.sh` | render the bytes `install` would write, for repos it refuses to touch | **Transitional** — retired once every repo is adopted; `repos status --json` and `install --dry-run` cover the same ground afterwards. `fullsend-ai/.fullsend` has no equivalent. |
| `config-drift.py` | renders each manifest entry and compares it with the repo's live config; also flags configs that fail to parse (duplicate YAML keys) | **Transitional** — superseded by `manifest-check.yml` + `drift-report.yml` once the fleet repo's manifest plane is live. |
| `preview-change.py` | shows exactly what `repos install` would change for one repo, before a PR exists; `--keep-runner` drops the GitHub runner churn, `--keep-events` keeps a repo's narrowed workflow triggers, and `--write DIR` produces commit-ready files | **Stays** while `config.DefaultGHRunner` cannot be declared per repo (fullsend-ai/fullsend#10015). |
| `keep-drift.sh` | applies a repository's `shim-policy.yaml` declaration to the branch install opened; writes only the declared files that differ and deletes nothing | **Stays** until fullsend can declare the runner and the shim's events per entry. |
| `commit-message.py`, `standardize-commits.sh` | force the 72-column title/body and a `Signed-off-by` on commits we push | **Stays** — every PR `fullsend repos install` opens carries `chore: update fullsend per-repo installation` with no sign-off, which fails gitlint wherever it is enabled. Applies to future installs, not just this migration. |
| `update-harness-pins` (not written) | refresh `base: agents@<sha>#sha256=` in repo-owned harness files | **Deferred** — see `KFLUXDP-1448`; may not be needed at all if those files move into the manifest. |

`build-fullsend.sh` and `manifest-validator/` live one level up and are
permanent: the fleet repo's `manifest-check` workflow proves every manifest
names the same ref, then builds both once from it (`--ref`) and shares the
binaries with every job. The manifest mode is kept for these probes, which
still render one manifest before a PR exists.

## Renderers (`main.go`, `build.sh`)

`build.sh` checks out `fullsend` at the manifest's `fullsend_ref` commit in a
worktree, builds `main.go` there, and leaves wrappers in `/tmp/bin`:

| wrapper | subcommand | renders |
|---|---|---|
| `renderprobe` | `render <manifest> <owner/repo>` | `.fullsend/config.yaml` body (marker excluded) |
| `shimprobe` | `shim <full-sha> <tag>` | `.github/workflows/fullsend.yaml` |
| `scaffoldprobe` | `scaffold <path> <full-sha> <tag>` | a thin caller, e.g. `prioritize.yml` |
| `templateprobe` | `template <install-path> <template-path> <full-sha> <tag>` | any template at an install path, e.g. `fullsend-fork-pr.yaml` |
| `pollprobe` | `poll <full-sha> <tag> <email:0\|1> <oauth:0\|1> [authorization-secret...]` | the managed Jira poll caller, e.g. `fullsend-poll-jira.yml` |
| `validate-manifest` | `validate <manifest>` | parses and validates the manifest |

```
./build.sh                       # default: v0.56.1 / 27c1d6ce
./build.sh d11de3ea0dde v0.57.1  # current pin (git accepts the short form here)
```

The output path must end in exactly `/probes` (no trailing slash or newline)
and its directory must be private to you (`0700`). The default is `/tmp/bin`; if it already exists with broader
permissions, `build.sh` refuses it. Do not just `chmod` it: existing entries may
be symlinks left by another user. Move it aside (`mv /tmp/bin /tmp/bin.old`)
and rerun so `build.sh` creates a fresh private directory.

Every component of the output path is checked: it must be owned by you or
root, and a shared component must be sticky. Missing components are created
`0700` one at a time, so a creation race fails instead of being followed.
Artifacts are published with exact-target renames, so an existing symlink is
replaced, never followed. The fix-up searches `/tmp/bin` and a local
`hack/probes` build; use `/tmp/bin` unless you have made `hack/probes` private
yourself.

The embedded workflow templates are baked in at build time, so **one binary
per release** — rebuild when the manifest's ref changes. `/tmp` is volatile; rebuild after
a wipe. `build.sh` records the built commit beside the wrappers, and
`preview-change.py` refuses to run when the requested ref names a different
commit. Those revision files are generated, not committed: after changing the
probe source, rebuild once; until then the preview fails closed with the
rebuild instruction.

### The `<ref>` passed to `shim`/`scaffold` must be the full commit SHA

The ref becomes a reusable-workflow reference,
`uses: fullsend-ai/fullsend/.github/workflows/<file>@<ref>`. GitHub resolves
that as a git ref, so a **short SHA is not valid**: the workflow fails to load
and the run ends with `conclusion: failure` and *zero jobs*, with no annotation
saying why. A full SHA, a branch, or a tag all work — and a short SHA "works"
in `build.sh` (git resolves it), which is exactly how the two get confused.

```
SHA=$(git -C "$FULLSEND_SRC" rev-parse d11de3ea0dde)   # full 40 chars
FULL=~/Projects/konflux-ci-dotfullsend/manifests/conforma/repos.yaml
/tmp/bin/shimprobe     "$SHA" v0.57.1 > /tmp/fullsend.yaml
/tmp/bin/scaffoldprobe .github/workflows/prioritize.yml "$SHA" v0.57.1 > /tmp/prioritize.yml
```

`emit` refuses an abbreviated SHA rather than rendering it, so the mistake
fails at render time instead of at workflow load time in CI. Converged repos
show the full SHA, e.g.
`reusable-dispatch.yml@d11de3ea0dde5aa652110b6716c19e000c426df7  # v0.57.1`.

### Duplicate YAML keys

`config-drift.py` matches repo entries for any owner (not just `konflux-ci`)
and refuses to print a clean result when it matches nothing — a manifest it
cannot parse into repos is a failure, not a pass.

It also reports a config that repeats a mapping key before anything else,
because PyYAML's `safe_load` keeps the last duplicate silently while
fullsend's decoder rejects the file outright (`mapping key "agents" already
defined at line 7`). A repo in that state looks healthy to every other check
we have and fails every dispatch, which is how `konflux-ci/renovate-log-analyzer`
sat broken on `main`.

## Previewing an install instead of accepting its PR

`repos install` opens its own PR, and that PR carries whatever the renderer emits
— including the GitHub runner image, which is compiled in (`ubuntu-24.04`) and
cannot be declared per repo yet. When the PR contains a real upgrade plus that
noise, prefer producing the change yourself:

```
./preview-change.py manifests/konflux-ci/repos.yaml konflux-ci/konflux-ci --keep-runner
./preview-change.py manifests/konflux-ci/repos.yaml konflux-ci/konflux-ci --keep-runner --write /tmp/w
```

The first form only diffs (nothing is written to the repo); the second leaves
commit-ready files in `/tmp/w`, with the repo's current `runner_image:` /
`runs-on:` values substituted back in, each key keeping its own value. `--write`
stages files only: a planned removal is printed, not applied, so remove that
path in the branch that takes the files. Commit and push those as a normal PR. Know what you are taking on: the result differs
from the render, so `repos status` will report drift for those files and the
next install will propose the runner change again — acceptable as a stopgap, not
as a permanent state.

`--keep-events` does the same for the shim's `on:` block. The template always
subscribes to `issues`, `issue_comment`, `pull_request` and
`pull_request_review`, and no manifest field selects them yet, so a repo that
deliberately went comment-only (`build-service`, `image-controller`) gets the
full set back on converge. The flag splices the repo's current block over the
rendered one, so the agents' own triggers — all `comment_added` — and the
workflow subscription agree.

Same bargain as `--keep-runner`, and sharper: the repo's bytes no longer match
the render, so `repos status` reports drift and `status-gate` stays red for that
repo. Use it only where the narrower subscription is deliberate policy, record
the repo as not-yet-clean, and drop the flag when the template follows the
config's triggers (ADR 0061, fullsend-ai/fullsend#2888).

## Holding a declared difference after install

`keep-drift.sh <manifest> <owner/repo> <checkout>` is the converge path's
fix-up. It renders the managed set from the manifest's ref, applies the
repository's `shim-policy.yaml` entries (one per managed file) — the shim's parameterised `runs-on:`
slot takes `runs_on`, the `runner_image:` slots take the optional
`runner_image`, and the shim's `on:` keeps only the declared `events` with the
release's `types:` — and writes back only the declared files that differ. A repository with no entry is
left untouched, a template literal is never rewritten, and a slot or event the
render cannot map exits 2. The module behind it is `hack/keep_drift.py`; see
[Shim policy](../../docs/shim-policy.md).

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

## Tracking

These files live in the working copy of `konflux-ci/.fullsend` and are not
committed anywhere yet; they should land with `manifests/konflux-ci/repos.yaml`
when that repo is repurposed into the fleet manifest repo.
