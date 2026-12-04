#!/usr/bin/env python3
"""Plan the repositories one manifest change touches.

Given two checked-out revisions of the manifests directory -- for example a
`git worktree add` of the merge base and of the head -- print the repositories
the change touches and how each one changed. Nothing is fetched, installed or
written: this is the decision half of apply-on-merge.

usage:
  plan_apply.py BASE_DIR HEAD_DIR

Every `repos.yaml` under a revision, at any depth, is one manifest. A
repository is identified by its `name` and may be declared only once across
all the manifests of one revision.

A repository is planned when it appears in only one revision, when the
manifest that declares it differs, or when its declaration changed. A move
between the fleet manifest and a team manifest is one change, never an
unrelated removal plus addition. Declarations are compared as parsed
documents, so a comment-only or formatting-only edit is not a change.

Output: one JSON object on stdout.

  {
    "repositories": [
      {"name": "konflux-ci/x", "change": "added",
       "manifest": "konflux-ci/repos.yaml", "manifest_before": null},
      {"name": "konflux-ci/y", "change": "removed",
       "manifest": null, "manifest_before": "konflux-ci/repos.yaml"},
      {"name": "konflux-ci/z", "change": "moved",
       "manifest": "konflux-ci/release-team/repos.yaml",
       "manifest_before": "konflux-ci/repos.yaml"},
      {"name": "konflux-ci/w", "change": "updated",
       "manifest": "konflux-ci/repos.yaml",
       "manifest_before": "konflux-ci/repos.yaml",
       "fields": ["config.roles"], "repaired_only": false}
    ],
    "summary": "4 repositories: 1 added, 1 updated, 1 moved, 1 removed; 3 to install"
  }

`change` is added, removed, moved or updated; records are sorted by name.
`manifest` is where the head revision declares the repository (null when
removed), `manifest_before` where the base revision declares it (null when
added); both are relative to the revision directory. `fields` lists the
dotted paths of the declaration that differ, and `repaired_only` says whether
every one of them is a field apply rewrites; both appear only when the
declaration changed. Lists compare as a whole, so a changed list is one path.

Only entries under `repos:` are compared. A change to a manifest's own
settings -- the pin, the mint URL -- is not attributed to one repository
here; whether it reinstalls that manifest's repositories is the apply job's
call, not the plan's.

The summary counts repositories. "to install" is the added, updated and moved
ones: they are the installs the apply job runs from the head manifest.
Removed repositories are reported so the change is visible, but nothing
uninstalls them.

A revision that is not a directory, holds no manifest (a wrong path cannot be
told apart from a total deletion), a manifest that does not parse or carries
an entry without a name, or a repository declared twice in one revision
cannot be planned.

Exit status: 0 planned, 2 could not plan. On 2 nothing is printed to stdout.
"""

import argparse
import json
import os
import sys

import yaml

EXIT_PLANNED = 0
EXIT_CANNOT_PLAN = 2

MANIFEST_NAME = "repos.yaml"
FORGES = ("github", "gitlab")

# Fields apply rewrites wholesale, so a change confined to one of them, or to
# anything under it, is repaired by the install that follows the merge. Any
# other change, including the agent list and the roles, is a declaration
# change.
REPAIRED_FIELDS = (
    "fullsend_ref",
    "agent_runner_tags",
    "control_runner_tags",
    "runner_tags",
    "config.inference.project",
    "config.inference.wif_provider",
    "config.tracker",
    "config.create_issues",
)

CHANGE_ORDER = ("added", "updated", "moved", "removed")
INSTALLED = ("added", "updated", "moved")


class CannotPlan(Exception):
    """An input the planner will not judge. Always exit 2, never a plan."""


def manifest_paths(root, label):
    """Every manifest file under one revision, named relative to its root."""
    if not os.path.isdir(root):
        raise CannotPlan(f"{label} is not a directory: {root}")
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        if MANIFEST_NAME in filenames:
            path = os.path.join(dirpath, MANIFEST_NAME)
            found.append(os.path.relpath(path, root).replace(os.sep, "/"))
    if not found:
        raise CannotPlan(f"{label} holds no {MANIFEST_NAME}: {root}")
    return sorted(found)


def manifest_entries(text, where):
    """The (name, entry) pairs a manifest declares, in file order."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CannotPlan(f"{where} does not parse as YAML: {exc}")
    if not isinstance(doc, dict):
        raise CannotPlan(f"{where} is not a YAML mapping")
    entries = []
    for forge in FORGES:
        section = doc.get(forge)
        if section is None:
            continue
        if not isinstance(section, dict):
            raise CannotPlan(f"{where}: {forge} is not a mapping")
        repos = section.get("repos")
        if repos is None:
            continue
        if not isinstance(repos, list):
            raise CannotPlan(f"{where}: {forge}.repos is not a list")
        for entry in repos:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                raise CannotPlan(f"{where}: a {forge}.repos entry has no name")
            entries.append((name, entry))
    return entries


def load_revision(root, label):
    """Map each repository declared in a revision to (manifest, entry)."""
    declared = {}
    for rel in manifest_paths(root, label):
        where = f"{label}/{rel}"
        try:
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise CannotPlan(f"{where}: cannot read: {exc}")
        for name, entry in manifest_entries(text, where):
            if name in declared:
                raise CannotPlan(
                    f"{name} is declared twice: {declared[name][0]} and {rel}"
                )
            declared[name] = (rel, entry)
    return declared


def changed_fields(before, after, prefix=""):
    """Dotted paths whose value differs between two parsed declarations."""
    if isinstance(before, dict) and isinstance(after, dict):
        paths = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else key
            if key not in before or key not in after:
                paths.append(path)
            else:
                paths.extend(changed_fields(before[key], after[key], path))
        return paths
    return [] if before == after else [prefix or "entry"]


def is_repaired(path):
    """Whether apply rewrites the field a changed path names."""
    return any(
        path == field or path.startswith(field + ".")
        for field in REPAIRED_FIELDS
    )


def plan_repositories(base, head):
    """The records one change produces, sorted by repository name."""
    records = []
    for name in sorted(set(base) | set(head)):
        before = base.get(name)
        after = head.get(name)
        record = {"name": name}
        if before is None:
            record.update(
                change="added", manifest=after[0], manifest_before=None
            )
        elif after is None:
            record.update(
                change="removed",
                manifest=None,
                manifest_before=before[0],
            )
        else:
            fields = changed_fields(before[1], after[1])
            if before[0] == after[0] and not fields:
                continue
            record.update(
                change="moved" if before[0] != after[0] else "updated",
                manifest=after[0],
                manifest_before=before[0],
            )
            if fields:
                record["fields"] = fields
                record["repaired_only"] = all(is_repaired(f) for f in fields)
        records.append(record)
    return records


def summarize(records):
    """One line a reviewer can read: what changed and what gets installed."""
    if not records:
        return "no repository changes; nothing to install"
    counts = {
        change: sum(1 for r in records if r["change"] == change)
        for change in CHANGE_ORDER
    }
    detail = ", ".join(f"{counts[c]} {c}" for c in CHANGE_ORDER if counts[c])
    to_install = sum(counts[c] for c in INSTALLED)
    noun = "repository" if len(records) == 1 else "repositories"
    return f"{len(records)} {noun}: {detail}; {to_install} to install"


def main(argv):
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("base", help="base revision of the manifests")
    parser.add_argument("head", help="head revision of the manifests")
    args = parser.parse_args(argv)
    try:
        base = load_revision(args.base, "base")
        head = load_revision(args.head, "head")
    except CannotPlan as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_PLAN
    records = plan_repositories(base, head)
    plan_doc = {"repositories": records, "summary": summarize(records)}
    print(json.dumps(plan_doc, indent=2))
    return EXIT_PLANNED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
