# config-renderer

Renders the exact bytes `fullsend repos install` would write, for repositories
it refuses to touch, without touching them. One program, four subcommands,
built from the release the fleet pins so the embedded templates and the
renderers match that release byte for byte.

`hack/fleet.py` keeps one toolchain per ref under
`~/.cache/fullsend-fleet/` (or `$XDG_CACHE_HOME/fullsend-fleet/`). It downloads
the release CLI, verifies it, fetches the release commit, builds `main.go`
inside that checkout, and writes the `config-renderer` binary beside the CLI:

| subcommand | renders |
|---|---|
| `render <manifest> <owner/repo>` | `.fullsend/config.yaml` body (marker excluded) |
| `shim <full-sha> <tag>` | `.github/workflows/fullsend.yaml` |
| `template <install-path> <template-path> <full-sha> <tag>` | any template at an install path, e.g. `.github/workflows/prioritize.yml` |
| `poll <full-sha> <tag> <email:0\|1> <oauth:0\|1> [authorization-secret...]` | the managed Jira poll caller, e.g. `fullsend-poll-jira.yml` |

Validation is `validate-manifest`, a separate program built from the same
checkout and reading a manifest the same way. The helpers that drive the
renderer — the preview, the fix-up, the commit rewriter — live one level up;
see [`../README.md`](../README.md).

```
python3 hack/fleet.py toolchain manifests/konflux-ci/repos.yaml
# toolchain: ~/.cache/fullsend-fleet/v0.57.1-amd64-<digest>
```

The embedded workflow templates are baked in at build time, so **one binary
per release**. `hack/fleet.py` keys the cache by ref, architecture, and the
local sources, so a ref change or a renderer edit produces a fresh entry
instead of a stale binary; a failed build publishes nothing.

### The `<ref>` passed to `shim`/`template` must be the full commit SHA

The ref becomes a reusable-workflow reference,
`uses: fullsend-ai/fullsend/.github/workflows/<file>@<ref>`. GitHub resolves
that as a git ref, so a **short SHA is not valid**: the workflow fails to load
and the run ends with `conclusion: failure` and *zero jobs*, with no annotation
saying why. A full SHA, a branch, or a tag all work — and a short SHA "works"
when git resolves it, which is exactly how the two get confused.

```
TOOLCHAIN=$(python3 hack/fleet.py toolchain manifests/konflux-ci/repos.yaml \
  | sed -n 's/^toolchain: //p')
SHA=$(git -C "$TOOLCHAIN/source" rev-parse d11de3ea0dde)   # full 40 chars
"$TOOLCHAIN/config-renderer" shim     "$SHA" v0.57.1 > /tmp/fullsend.yaml
"$TOOLCHAIN/config-renderer" template .github/workflows/prioritize.yml \
  .github/workflows/prioritize.yml "$SHA" v0.57.1 > /tmp/prioritize.yml
```

`emit` refuses an abbreviated SHA rather than rendering it, so the mistake
fails at render time instead of at workflow load time in CI. Converged repos
show the full SHA, e.g.
`reusable-dispatch.yml@d11de3ea0dde5aa652110b6716c19e000c426df7  # v0.57.1`.
