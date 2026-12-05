#!/usr/bin/env python3
"""Plan the repositories one manifest change touches.

Given two checked-out revisions of the manifests directory -- for example a
`git worktree add` of the merge base and of the head -- print the repositories
the change touches and how each one changed. Nothing is fetched, installed or
written: this is the decision half of apply-on-merge.

usage:
  plan_apply.py BASE_DIR HEAD_DIR

`build_plan(base_docs, head_docs)` makes the same decision over the two
parsed manifest sets -- {path relative to the revision: document} -- so a
caller that has already parsed them can skip the filesystem.

Every `repos.yaml` under a revision, at any depth, is one manifest. A
repository is identified by its `name` and may be declared only once across
all the manifests of one revision.

A repository is planned when it appears in only one revision, when the
manifest that declares it differs, or when its declaration changed.
Declarations are compared as parsed documents, so a comment-only or
formatting-only edit is not a change.

A move between manifests is one record, and it installs only when the
destination would render differently: the declaration changed with it, or the
two manifests differ in what they render from -- the forge their entry sits
under, the pin, the mint URL, inference. A move between manifests that agree
on those plans no install.

Output: one JSON object on stdout.

  {
    "repositories": [
      {"name": "konflux-ci/x", "change": "added",
       "manifest": "konflux-ci/repos.yaml", "manifest_before": null,
       "install": true},
      {"name": "konflux-ci/y", "change": "removed",
       "manifest": null, "manifest_before": "konflux-ci/repos.yaml",
       "install": false},
      {"name": "konflux-ci/z", "change": "moved",
       "manifest": "konflux-ci/release-team/repos.yaml",
       "manifest_before": "konflux-ci/repos.yaml",
       "install": false},
      {"name": "konflux-ci/w", "change": "updated",
       "manifest": "konflux-ci/repos.yaml",
       "manifest_before": "konflux-ci/repos.yaml",
       "fields": ["config.roles"], "repaired_only": false,
       "install": true}
    ],
    "summary": "4 repositories: 1 added, 1 updated, 1 moved, 1 removed; 2 to install"
  }

`change` is added, removed, moved or updated; records are sorted by name.
`install` says whether the apply job runs the installer for it: yes for an
added or updated entry, and for a move whose destination renders differently;
no for a move between equivalent manifests or for a removal.
`manifest` is where the head revision declares the repository (null when
removed), `manifest_before` where the base revision declares it (null when
added); both are relative to the revision directory. `fields` lists the
dotted paths of the declaration that differ, and `repaired_only` says whether
every one of them is inside a block apply renders wholesale
(`config.tracker`, `config.inference`); both appear only when the declaration
changed. Lists compare as a whole, so a changed list is one path.

Only entries under `repos:` decide which repositories a change touches, and
a change to a manifest's own settings -- the pin, the mint URL -- is not
attributed to one repository here; whether it reinstalls that manifest's
repositories is the apply job's call. A move does compare them, because the
destination manifest is what would render the repository.

The summary counts repositories, and "to install" is the number of records
with `install` true -- the installs the apply job runs from the head
manifest. Removed repositories are reported so the change is visible, but
nothing uninstalls them.

A revision that is not a directory, holds no manifest (a wrong path cannot be
told apart from a total deletion), a manifest that cannot be read, does not
parse, repeats a key or carries an entry without a name, or a repository
declared twice in one revision cannot be planned.

Exit status: 0 planned, 2 could not plan. On 2 nothing is printed to stdout.
"""

import argparse
import json
import os
import sys
from typing import NamedTuple

import yaml

EXIT_PLANNED = 0
EXIT_CANNOT_PLAN = 2

MANIFEST_NAME = "repos.yaml"
FORGES = ("github", "gitlab")

# Blocks apply renders wholesale from an entry, so a change confined to one of
# them, or to anything under it, is repaired by the install that follows the
# merge. Any other change in an entry -- the roles, the allowed resources, the
# agent list -- is a declaration change.
REPAIRED_FIELDS = ("config.tracker", "config.inference")

CHANGE_ORDER = ("added", "updated", "moved", "removed")


class CannotPlan(Exception):
    """An input the planner will not judge. Always exit 2, never a plan."""


class _ManifestLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping repeating a key.

    `yaml.safe_load` keeps the last value of a repeated key, which would drop
    the repositories an earlier value declared before they are checked.
    """

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in keys:
                raise yaml.YAMLError(f"duplicate key {key!r}")
            keys.append(key)
        return super().construct_mapping(node, deep=deep)


class Declared(NamedTuple):
    """Where one revision declares a repository, and what it declares."""

    manifest: str
    settings: dict
    entry: dict


def read_revision(root, label):
    """Every manifest under one revision, parsed, keyed by relative path."""
    if not os.path.isdir(root):
        raise CannotPlan(f"{label} is not a directory: {root}")

    def failed(error):
        raise CannotPlan(
            f"{label}: cannot read {error.filename}: {error.strerror}"
        )

    docs = {}
    for dirpath, dirnames, filenames in os.walk(root, onerror=failed):
        if MANIFEST_NAME not in filenames:
            continue
        path = os.path.join(dirpath, MANIFEST_NAME)
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeError) as exc:
            raise CannotPlan(f"{label}/{rel}: cannot read: {exc}")
        try:
            docs[rel] = yaml.load(text, Loader=_ManifestLoader)
        except yaml.YAMLError as exc:
            raise CannotPlan(f"{label}/{rel} does not parse as YAML: {exc}")
    if not docs:
        raise CannotPlan(f"{label} holds no {MANIFEST_NAME}: {root}")
    return docs


def render_settings(doc, forge):
    """What a manifest contributes to a render besides one entry."""
    settings = {k: v for k, v in doc.items() if k not in FORGES}
    settings[forge] = {k: v for k, v in doc[forge].items() if k != "repos"}
    return settings


def declared_entries(docs):
    """Map each repository one revision declares to where and to what."""
    declared = {}
    for rel in sorted(docs):
        doc = docs[rel]
        if not isinstance(doc, dict):
            raise CannotPlan(f"{rel} is not a YAML mapping")
        for forge in FORGES:
            section = doc.get(forge)
            if section is None:
                continue
            if not isinstance(section, dict):
                raise CannotPlan(f"{rel}: {forge} is not a mapping")
            repos = section.get("repos")
            if repos is None:
                continue
            if not isinstance(repos, list):
                raise CannotPlan(f"{rel}: {forge}.repos is not a list")
            settings = render_settings(doc, forge)
            for entry in repos:
                name = entry.get("name") if isinstance(entry, dict) else None
                if not isinstance(name, str) or not name:
                    raise CannotPlan(
                        f"{rel}: a {forge}.repos entry has no name"
                    )
                if name in declared:
                    raise CannotPlan(
                        f"{name} is declared twice: "
                        f"{declared[name].manifest} and {rel}"
                    )
                declared[name] = Declared(rel, settings, entry)
    return declared


def changed_fields(before, after, prefix=""):
    """Dotted paths whose value differs between two parsed declarations."""
    if isinstance(before, dict) and isinstance(after, dict):
        paths = []
        for key in sorted(set(before) | set(after), key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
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


def plan_one(name, before, after):
    """The record for one repository, or None when nothing about it changed."""
    if before is None:
        return {
            "name": name,
            "change": "added",
            "manifest": after.manifest,
            "manifest_before": None,
            "install": True,
        }
    if after is None:
        return {
            "name": name,
            "change": "removed",
            "manifest": None,
            "manifest_before": before.manifest,
            "install": False,
        }
    fields = changed_fields(before.entry, after.entry)
    moved = before.manifest != after.manifest
    if not moved and not fields:
        return None
    rerender = bool(fields) or before.settings != after.settings
    record = {
        "name": name,
        "change": "moved" if moved else "updated",
        "manifest": after.manifest,
        "manifest_before": before.manifest,
        "install": rerender if moved else True,
    }
    if fields:
        record["fields"] = fields
        record["repaired_only"] = all(is_repaired(f) for f in fields)
    return record


def summarize(records):
    """One line a reviewer can read: what changed and what gets installed."""
    if not records:
        return "no repository changes; nothing to install"
    counts = {
        change: sum(1 for r in records if r["change"] == change)
        for change in CHANGE_ORDER
    }
    detail = ", ".join(f"{counts[c]} {c}" for c in CHANGE_ORDER if counts[c])
    to_install = sum(1 for r in records if r["install"])
    noun = "repository" if len(records) == 1 else "repositories"
    return f"{len(records)} {noun}: {detail}; {to_install} to install"


def build_plan(base_docs, head_docs):
    """The plan for one change: its records and their summary."""
    base = declared_entries(base_docs)
    head = declared_entries(head_docs)
    records = []
    for name in sorted(set(base) | set(head)):
        record = plan_one(name, base.get(name), head.get(name))
        if record is not None:
            records.append(record)
    return {"repositories": records, "summary": summarize(records)}


def main(argv):
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("base", help="base revision of the manifests")
    parser.add_argument("head", help="head revision of the manifests")
    args = parser.parse_args(argv)
    try:
        plan = build_plan(
            read_revision(args.base, "base"), read_revision(args.head, "head")
        )
    except CannotPlan as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_PLAN
    print(json.dumps(plan, indent=2))
    return EXIT_PLANNED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
