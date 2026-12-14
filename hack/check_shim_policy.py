#!/usr/bin/env python3
"""Check a manifest's shim-policy declarations and their pair invariant.

`shim-policy.yaml` sits beside the manifest it qualifies and names the
repositories that deliberately differ from the render in a way fullsend cannot
express yet: the runner image and the shim's event list. Only the kept-drift
fix-up (`hack/keep_drift.py`) reads it. `expected-drift.yaml` keeps its own
meaning — what to forgive — and the two must agree: a policy entry without a
declaration is enforcement the nightly gate calls drift, and a shim declaration
without a policy entry is forgiveness with nothing enforcing it.

usage:
  check_shim_policy.py --manifest MANIFEST [--policy FILE] [--expected-drift FILE]

The policy and declaration default to beside the manifest. A missing policy or
expected-drift file is no declarations. Exit status: 0 clean, 1 problems,
2 could not check.
"""

import argparse
import os
import re
import sys

import yaml

from check_status import (
    CannotCheck,
    declared_entries,
    match_entry,
    parse_manifest,
    read_text,
)

SHIM_PATH = ".github/workflows/fullsend.yaml"
POLLER_PATH = ".github/workflows/fullsend-poll-jira.yml"
PRIORITIZE_PATH = ".github/workflows/prioritize.yml"
MANAGED_RUNNER_FILES = (SHIM_PATH, POLLER_PATH, PRIORITIZE_PATH)
POLICY_FILE = "shim-policy.yaml"
EXPECTED_FILE = "expected-drift.yaml"
POLICY_KEYS = ("name", "file", "runs_on", "runner_image", "events")
RUNNER_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
WORKFLOW_EVENTS = frozenset(
    """    branch_protection_rule check_run check_suite create delete deployment
    deployment_status discussion discussion_comment fork gollum issue_comment
    issues label merge_group milestone page_build project project_card
    project_column public pull_request pull_request_review
    pull_request_review_comment pull_request_target push registry_package release
    repository_dispatch schedule status watch workflow_call workflow_dispatch
    workflow_run
    """.split()
)

EXIT_CLEAN = 0
EXIT_PROBLEMS = 1
EXIT_CANNOT_CHECK = 2


class _PolicyLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping repeating a key."""

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in keys:
                raise yaml.YAMLError(f"duplicate key {key!r}")
            keys.append(key)
        return super().construct_mapping(node, deep=deep)


def parse_policy(text):
    """The policy document, or None with the problems that stop it parsing."""
    try:
        doc = yaml.load(text, Loader=_PolicyLoader)
    except yaml.YAMLError as exc:
        return None, [f"does not parse as YAML: {exc}"]
    if not isinstance(doc, dict):
        return None, ["is not a YAML mapping"]
    version = doc.get("version")
    problems = []
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        problems.append(f"version is {version!r}, not 1")
    return doc, problems


def check(manifest_text, policy_text, expected_text):
    """Every problem with one manifest's shim-policy declarations."""
    declared = declared_entries(parse_manifest(manifest_text, "the manifest"), "the manifest")
    problems = []
    names = []
    shim_names = []
    seen = set()
    seen_names = set()
    seen_shim = set()
    if policy_text is not None:
        doc, problems = parse_policy(policy_text)
        if doc is not None:
            repos = doc.get("repos")
            if not isinstance(repos, list):
                problems.append("has no repos list")
            else:
                for index, entry in enumerate(repos):
                    if not isinstance(entry, dict):
                        problems.append(f"repository entry {index} is not a mapping")
                        continue
                    name = entry.get("name")
                    if not isinstance(name, str) or not name:
                        problems.append(f"repository entry {index} has no name")
                        continue
                    if any(char in name for char in "*?["):
                        problems.append(
                            f"project {name} is a pattern, not one repository"
                        )
                        continue
                    path = entry.get("file")
                    if not isinstance(path, str) or path not in MANAGED_RUNNER_FILES:
                        problems.append(
                            f"project {name} file is not a managed runner file: "
                            f"{path!r}"
                        )
                        continue
                    if (name.lower(), path) in seen:
                        problems.append(
                            f"project {name} is listed twice for {path}"
                        )
                        continue
                    seen.add((name.lower(), path))
                    if name.lower() not in seen_names:
                        seen_names.add(name.lower())
                        names.append(name)
                    if path == SHIM_PATH and name.lower() not in seen_shim:
                        seen_shim.add(name.lower())
                        shim_names.append(name)
                    if match_entry(name, declared, "the manifest") is None:
                        problems.append(
                            f"project {name} is not declared in the manifest beside it"
                        )
                    problems.extend(_entry_problems(entry, name))
    declarations, declaration_problems = _declarations(expected_text)
    problems.extend(declaration_problems)
    for name in names:
        if SHIM_PATH not in declarations.get(name.lower(), ()):
            problems.append(
                f"project {name} has a policy entry but no expected-drift "
                f"declaration for {SHIM_PATH}"
            )
    shim_seen = {name.lower() for name in shim_names}
    policy_files = {}
    if policy_text is not None:
        doc, _ = parse_policy(policy_text)
        for entry in (doc or {}).get("repos") or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            path = entry.get("file")
            if isinstance(name, str) and isinstance(path, str):
                policy_files.setdefault(name.lower(), set()).add(path)
    for name, fields in declarations.items():
        if SHIM_PATH in fields and name not in shim_seen:
            problems.append(
                f"project {name} declares drift on {SHIM_PATH} but has no "
                f"policy entry for {SHIM_PATH}"
            )
        for field in fields:
            if field in MANAGED_RUNNER_FILES and field != SHIM_PATH:
                if field not in policy_files.get(name, set()):
                    problems.append(
                        f"project {name} declares drift on {field} but has no "
                        f"policy entry for {field}"
                    )
    return problems


def _entry_problems(entry, name):
    """Every problem with one repository's policy entry."""
    problems = [
        f"project {name} has unknown key {key!r}"
        for key in entry
        if key not in POLICY_KEYS
    ]
    path = entry.get("file")
    for key in ("runs_on", "events"):
        if key in entry and path != SHIM_PATH:
            problems.append(
                f"project {name} {key} applies only to {SHIM_PATH}"
            )
    if not any(key in entry for key in ("runs_on", "runner_image", "events")):
        problems.append(
            f"project {name} declares neither runs_on, runner_image nor events"
        )
    for key in ("runs_on", "runner_image"):
        if key not in entry:
            continue
        runner = entry[key]
        if not isinstance(runner, str) or RUNNER_LABEL.fullmatch(runner) is None:
            problems.append(
                f"project {name} {key} is not one runner label: {runner!r}"
            )
            continue
        try:
            parsed = yaml.safe_load(f"value: {runner}")["value"]
        except (yaml.YAMLError, ValueError):
            parsed = None
        if not isinstance(parsed, str):
            problems.append(
                f"project {name} {key} is not a string label: {runner!r}"
            )
    if "events" in entry:
        events = entry["events"]
        if not isinstance(events, list) or not events:
            problems.append(f"project {name} events is not a non-empty list")
        else:
            seen = set()
            for event in events:
                if not isinstance(event, str) or event not in WORKFLOW_EVENTS:
                    problems.append(
                        f"project {name} events names {event}, which is not "
                        "a workflow event"
                    )
                elif event in seen:
                    problems.append(f"project {name} lists event {event} twice")
                else:
                    seen.add(event)
    return problems


def _declarations(text):
    """Repository name -> drift fields, plus the problems reading the file."""
    if text is None:
        return {}, []
    try:
        doc = yaml.load(text, Loader=_PolicyLoader)
    except yaml.YAMLError as exc:
        return {}, [f"the expected-drift file does not parse as YAML: {exc}"]
    if not isinstance(doc, dict):
        return {}, ["the expected-drift file is not a YAML mapping"]
    repos = doc.get("repos")
    found = {}
    for entry in repos if isinstance(repos, list) else []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        fields = entry.get("fields")
        if not isinstance(name, str) or not isinstance(fields, list):
            continue
        key = name.lower()
        if key in found:
            return {}, [f"the expected-drift file lists {name} twice"]
        found[key] = {
            item["field"]
            for item in fields
            if isinstance(item, dict) and isinstance(item.get("field"), str)
        }
    return found, []


def main(argv):
    parser = argparse.ArgumentParser(
        description="Check a manifest's shim-policy declarations."
    )
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--policy", default=None)
    parser.add_argument("--expected-drift", default=None)
    args = parser.parse_args(argv)

    directory = os.path.dirname(args.manifest)
    policy_path = args.policy or os.path.join(directory, POLICY_FILE)
    expected_path = args.expected_drift or os.path.join(directory, EXPECTED_FILE)
    try:
        manifest_text = read_text(args.manifest, "the manifest")
        policy_text = None
        if args.policy or os.path.exists(policy_path):
            policy_text = read_text(policy_path, "the shim policy")
        expected_text = None
        if args.expected_drift or os.path.exists(expected_path):
            expected_text = read_text(expected_path, "the expected-drift file")
        problems = check(manifest_text, policy_text, expected_text)
    except (CannotCheck, UnicodeDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_CHECK

    for problem in problems:
        print(f"problem: {policy_path}: {problem}")
    if problems:
        return EXIT_PROBLEMS
    if policy_text is None:
        print(f"ok: no shim-policy file beside {args.manifest}")
    else:
        print(f"ok: {policy_path} matches {args.manifest}")
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
