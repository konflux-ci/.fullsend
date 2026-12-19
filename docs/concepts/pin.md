---
title: pin
type: concept
description: One fullsend_ref for the whole fleet, proved by pin-agreement and built into one toolchain.
---

# pin — one release for the whole fleet

One job: explain what `github.fullsend_ref` selects, why every manifest must
agree, and what the one toolchain is.

## The declaration

Every `manifests/**/repos.yaml` carries `github.fullsend_ref`, a release tag
such as `v0.57.1`. [`hack/check_fleet_pin.py`](../../hack/check_fleet_pin.py)
reads it with `manifest_ref`, which refuses a missing value, the literal
`none`, or one containing anything outside `[a-zA-Z0-9._-]`.

The ref is not advice: it selects the release whose renderer writes the
managed files, whose CLI talks to the forge, and whose renderer produces the
bytes a preview compares. Two refs in one fleet would mean two programs making
decisions about the same repositories.

## pin-agreement is a validate rule

`check_fleet_pin.py agreement <manifest>...` is a pure check over all the
manifests. It takes the value the most manifests share; if exactly one value
has the majority, every manifest naming another value fails. If no value has a
majority, every manifest fails — the check will not pick a winner between two
equal camps. `fleet validate` runs it before anything else, and the
`fleet-pin` job runs it as the first step of every pull request.

The rule is what makes a bump safe to review as one line in every file: a
partial bump fails `pin-agreement` instead of splitting the fleet across two
CLIs.

## One toolchain, built once

Once agreement is proved, the `fleet-pin` job calls `hack/fleet.py toolchain`
on the first manifest in sorted order. The driver produces one cache entry
holding:

- the release's Linux CLI, downloaded from the release and accepted only after
  its checksums verify against the release workflow's cosign signature;
- `validate-manifest`, built from the release commit with the copy in
  `hack/manifest-validator/`;
- `config-renderer`, which renders the managed set, and `release-facts`,
  which answers what the release itself reports, built from the same commit.

The entry is keyed by the ref, the architecture, and a digest of the local
build sources (`hack/build-fullsend.sh`, `hack/manifest-validator/`,
`hack/config-renderer/`, `hack/release-facts/`, `hack/fleetmanifest/`), so a
renderer, release-facts or loader edit, or a ref change, produces a new entry instead
of a stale one. It is published by rename only after every step succeeds, and
the cache directory must be private to the operator. A failure leaves no
half-toolchain and never falls back.

Every job that needs a program downloads that one artifact, so both sides of a
comparison are the same programs from the same commit. `FULLSEND_SRC` points
at the pinned checkout, which is how tools that ask "what does this release
manage?" read the same release the CLI was built from.

## Rendered references carry the tag

A reusable workflow reference is
`uses: fullsend-ai/fullsend/.github/workflows/<file>@<ref>  # <tag>`.
`check_fleet_pin.py refs --tag TAG [--commit SHA] PATH...` checks every such
line under the paths given (CI passes `.github`) against the fleet pin: the
comment must equal the tag, a full 40-character SHA is required when the commit
is known, an abbreviated SHA is rejected outright, and a mutable ref fails once
the commit is known. A hand-edited ref that no longer matches its comment is
caught here rather than in fifty downstream repositories.

## What a bump moves

Only the ref line changes in this repository. The ref selects the renderer, so
a bump then re-renders every managed repository; the order and the commands
are in [Bump the CLI](../runbooks/bump-the-cli.md). Expected-drift
declarations do not carry a version; they name files and fields, so a bump
does not edit them.

A change that moves the ref is reviewed on the **pin** axis; any other change
is on the **config** axis. The axes are explained in [Review a manifest
change](../runbooks/review-a-manifest-change.md).

## Building one ref without editing anything

`hack/build-fullsend.sh --ref TAG OUTPUT_DIRECTORY MANIFEST` builds a named
release tag instead of the manifest's ref. It proves the tag resolves to a
release commit before building, so a ref that does not resolve fails at build
time in this repository rather than after many downstream comparisons. The
driver's `toolchain` command is the supported local path; see
[`skills/fullsend-fleet/SKILL.md`](../../skills/fullsend-fleet/SKILL.md) for the
full set of guardrails.
