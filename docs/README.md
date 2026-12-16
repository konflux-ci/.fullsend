---
title: docs
type: index
description: Entry router from a task to its runbook and the concepts behind it.
---

# docs — router for the control plane's concepts and runbooks

This is the entry file for `docs/`. The repository root
[`README.md`](../README.md) is the front door: layout, what runs on a pull
request, and what does not exist yet. [`MIGRATION.md`](../MIGRATION.md) is the
ordered retirement of the legacy org-config mode. Neither is repeated here.

This page routes; it carries no concept or runbook content.

## Find your task

| If you are… | Runbook | Concepts it rests on |
|---|---|---|
| moving the fleet to a new fullsend release | [Bump the CLI](runbooks/bump-the-cli.md) | [The pin](concepts/pin.md), [The driver](concepts/driver.md) |
| reviewing a manifest change before it merges | [Review a manifest change](runbooks/review-a-manifest-change.md) | [The driver](concepts/driver.md), [The pin](concepts/pin.md) |
| declaring a repository fullsend should manage | [Adopt a repository](runbooks/adopt-a-repository.md) | [The managed set](concepts/managed-set.md), [The pin](concepts/pin.md) |
| repairing a repository that no longer matches its declaration | [Converge a repository](runbooks/converge.md) | [The managed set](concepts/managed-set.md), [The driver](concepts/driver.md) |
| keeping a runner or event difference fullsend cannot express | [Hold a shim difference](runbooks/hold-a-shim-difference.md) | [The shim](concepts/shim.md), [Expected drift](concepts/expected-drift.md) |
| previewing an install or a converge before accepting its pull request | [Preview an install](runbooks/preview-an-install.md) | [The shim](concepts/shim.md), [Expected drift](concepts/expected-drift.md) |
| an apply failed, stopped halfway, or exited 2 | [Recover a failed apply](runbooks/recover-a-failed-apply.md) | [The driver](concepts/driver.md) |
| granting, checking or rotating a credential | [Credentials](runbooks/credentials.md) | [The driver](concepts/driver.md) |

## Find a fact

| Question | Concept |
|---|---|
| What does `repos install` write, and what does it leave alone? | [The managed set](concepts/managed-set.md) |
| Why must every manifest name the same `fullsend_ref`? | [The pin](concepts/pin.md) |
| Why does a repository keep a value the render does not produce? | [The shim](concepts/shim.md) |
| Why is some drift reported and not failed? | [Expected drift](concepts/expected-drift.md) |
| Where does the logic live, and what may a workflow do? | [The driver](concepts/driver.md) |

## What is here

- [`concepts/`](concepts/CONTEXT.md) — one fact per file: the managed set, the
  pin, the shim, expected drift, the driver. Read one when a runbook's step
  asks why.
- [`runbooks/`](runbooks/CONTEXT.md) — one operation per file, all stamped
  from [`_templates/runbook.md`](_templates/runbook.md): when to use, inputs,
  numbered steps naming a real command, check, rollback.
- `_tools/` and `_templates/` — the link checker and the blank runbook. They
  are not content.

## Former paths

`docs/shim-policy.md` was moved to [concepts/shim.md](concepts/shim.md) in
KFLUXDP-1503. Its content is preserved there; the sections that were a recipe
moved to [Hold a shim difference](runbooks/hold-a-shim-difference.md). Its
hand-maintained table of current declarations was replaced by links to the
manifests, which are the source of those values.

## Untracked sources

Raw material for the Renovate-driven upgrade, not tracked by this
repository and not in this branch:

- `docs/design/renovate-driven-fleet-upgrades.md` — the design proposal:
  `manifests/**/repos.yaml` as the only authored desired state, with Renovate
  as the per-repo agent that renders the change locally and opens the pull
  request (KFLUXDP-1465).
- `docs/research/github-agentic-workflows-fleet-upgrades.md` — research into
  GitHub Agentic Workflows for the same upgrade: the CentralRepoOps shape,
  one worker run per target repository.
- `docs/research/renovate-tekton-manager.md` — research into how Renovate was
  taught to read Tekton files, the background for how the design registers
  its own manager.

All three stay untracked in the developer's checkout: when the design lands,
classify them into this tree; if it is dropped, archive them rather than
delete them.

## Check

Run from the repository root. The root passed to the checker is the
repository, so an `Inputs` path is exactly the path a reader would type. Every
relative link and every input must resolve; the command exits 1 and lists what
broke otherwise:

```
python -I docs/_tools/links.py .
```
