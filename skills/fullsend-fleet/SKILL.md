---
name: fullsend-fleet
description: Run the fullsend control-plane loop locally for one manifest — validate, status, plan, apply, drift, and (later) fixup — with your own token. Use when a person cloning konflux-ci/.fullsend wants the verdicts CI would give without opening a pull request, or wants to converge one manifest by hand.
---

# fullsend-fleet

This skill does **not** replace the pull-request gate or the nightly report.
Nothing here blocks a bad merge, and nothing here runs at 06:00. It is the
local operator loop: the same rules CI runs, over a checkout you already have,
on your own token.

## What it is

`skills/fullsend-fleet/fleet.py` is a thin wrapper. Every verdict comes from
the tool in `hack/` that CI also runs; the wrapper owns no rule and copies no
tool. Reading a verdict here and reading the same verdict in CI is reading the
same code.

Run it from the repository root:

```
python3 skills/fullsend-fleet/fleet.py <command> ...
```

## Commands

| command | use | what decides the verdict |
|---|---|---|
| `validate [MANIFEST ...]` | check manifests before you push | `hack/check_fleet_pin.py manifest`, `hack/check-manifest-overlap.sh`, `hack/check_expected_drift.py`, and the pinned `validate-manifest` |
| `status MANIFEST` | one manifest's live drift, as the change-scoped check would report it | `fullsend repos status --json`, classified by `hack/check_status.py` |
| `plan BASE HEAD` | what a branch would touch, before merging it | `hack/plan_apply.py` over the two git revisions |
| `apply MANIFEST` | converge the fleet by hand | `fullsend repos install --dry-run`, then `install` |
| `drift MANIFEST [--issues FILE] [--run-url URL]` | what the nightly report would open, update, reopen or close | `hack/drift_report.py` |
| `fixup MANIFEST` | the kept-drift verdict | **not yet available**; see below |

`validate` with no arguments checks every `manifests/**/repos.yaml`. When you
name one manifest, its pin, declarations and validator are checked, and the
overlap check still runs over everything in the repository — the same set the
pull-request gate passes it — so one manifest cannot hide a duplicate declared
in another.

`status` judges the manifest as a change: the base is the manifest at
`git merge-base HEAD origin/main`, so the verdict is the one the pull-request
gate would give your branch. A manifest that is new against `origin/main` is
judged as an addition. `origin/main` must be fetched; without it the wrapper
stops rather than compare the manifest with itself.

`plan` takes any two git revisions, for example `origin/main HEAD` or
`origin/main my-branch`.

`drift` needs the existing issues to say what would be closed or updated; pass
`--issues` a JSON list of `{"number", "title", "state"}`. Without it, every
drifted repository reads as `open`.

## Authentication

`status`, `drift` and `apply` use the operator's own token: `GH_TOKEN` or
`GITHUB_TOKEN` from your environment, else the entry in your git credential
store. The wrapper never reads a shared secret from this repository or its
workflows. Before it contacts a forge it prints who is authenticated, and it
stops if it cannot confirm a login.

`plan` is offline and uses no token. `validate` uses no token either, but its
first run fetches the pin's release from GitHub to build `validate-manifest`;
after that the build is cached by pin.

## Guardrails the wrapper enforces

These are not advice; the wrapper refuses without them:

- **The pinned CLI is built once.** The first command that needs the binary
  runs `hack/build-fullsend.sh --pin`, which proves the pin is a release tag
  and builds `fullsend` and `validate-manifest` from that commit. The result
  is cached under `$TMPDIR/fullsend-fleet/<pin>/` and reused for every later
  command at that pin.
- **A stale probe build is refused.** When a probe build record is visible —
  `/tmp/bin/fullsend-source-revision`, where `hack/probes/build.sh` writes it
  by default, or one beside `hack/probes/` — it must name the pin's commit, or
  the wrapper stops and tells you to rebuild. A checkout with no record has
  nothing stale to compare; the preview that renders bytes still refuses to
  run without one.
- **A manifest off the pin stops the run.** Every command that reads a
  manifest checks its `github.fullsend_ref` against `fullsend.pin` first.
- **`apply` refuses a dirty manifest.** `fullsend repos install` rewrites the
  file it is given while recording install defaults, so a manifest with
  uncommitted changes is refused rather than overwritten. After a successful
  install the wrapper prints `git diff` for the manifest.
- **`apply` never passes `--direct`.** There is no flag to pass it: the
  command is built by the wrapper. Changes arrive as pull requests in the
  managed repositories.
- **`apply` is a dry run first.** The real install runs only after
  `install --dry-run` succeeds.

## fixup waits for KFLUXDP-1479

`fixup` is the one command that depends on another ticket and may land later.
Today it prints that it is unavailable and exits 2. When 1479 lands its
verdict is settled: compare the kept render with the default branch. Equal
means **"nothing to deliver, close the pull request"**, and the wrapper writes
nothing.

## Tests

The delegation is tested, not assumed: `hack/tests/test_fullsend_fleet.py`
changes a rule inside a `hack/` tool and expects the wrapper's verdict to move
with it. Run the house suite with

```
python3 -B -m unittest discover -s hack/tests
```
