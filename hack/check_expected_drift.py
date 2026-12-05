#!/usr/bin/env python3
"""Check a manifest's expected-drift declarations.

`expected-drift.yaml` sits beside the manifest it qualifies. It names
concrete repositories the manifest declares and, for each, drift fields a
reviewer has declared structural, each with a reason. This check is the guard
over that file: a stale repository name, a pattern that could never match a
`repos status` row, a field listed twice, a repeated mapping key, or a field
without a reason is a problem a reviewer cannot see.

The `field` value must equal the `field` `repos status --json` reports for the
drift on that repository. The names come from the pinned fullsend source
(internal/repos), not from a guess: a component name loses only its category
prefix (`schedule:event-poll` -> `event-poll`, `var:FULLSEND_MINT_URL` ->
`FULLSEND_MINT_URL`); scaffold and orphan paths and orphan variable names are
used as they stand; and a few are literal (`fullsend_ref`, `gitlab-webhook`,
`gitlab-trigger-account`, `protected-ref-pipeline`, `gitlab-role:<role>`,
`gitlab-service-account:<id>`, `vendored-assets`, `.fullsend/config.yaml`,
`.fullsend/config.base.yaml`). A mismatched name never matches, so it
suppresses nothing and looks fine forever.

usage:
  check_expected_drift.py --manifest MANIFEST [--expected-drift FILE]

--expected-drift defaults to `expected-drift.yaml` beside the manifest. No such
file is no declarations, which is clean; a file named explicitly that is absent
or unreadable, and a manifest that cannot be judged, are exit 2. A declaration
that cannot be checked is never a quiet pass.

Exit status: 0 clean, 1 problems, 2 could not check.
"""

import argparse
import os
import sys

import yaml

from check_status import (
    CannotCheck,
    declared_entries,
    name_matches,
    parse_manifest,
    read_text,
)

EXIT_CLEAN = 0
EXIT_PROBLEMS = 1
EXIT_CANNOT_CHECK = 2


class _DeclarationLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping repeating a key.

    `yaml.safe_load` keeps the last value of a repeated key, which would drop
    the declarations an earlier value made before they are checked.
    """

    def construct_mapping(self, node, deep=False):
        keys = []
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in keys:
                raise yaml.YAMLError(f"duplicate key {key!r}")
            keys.append(key)
        return super().construct_mapping(node, deep=deep)


def check(expected_text, manifest_text):
    """Every problem with one expected-drift file, read against its manifest."""
    declared = list(
        declared_entries(parse_manifest(manifest_text, "the manifest"), "the manifest")
    )
    doc, problems = _parse_declaration(expected_text)
    if doc is None:
        return problems
    repos = doc.get("repos")
    if not isinstance(repos, list):
        problems.append("has no repos list")
        return problems
    seen = set()
    for index, repo in enumerate(repos):
        if not isinstance(repo, dict):
            problems.append(f"repository entry {index} is not a mapping")
            continue
        name = repo.get("name")
        if not isinstance(name, str) or not name:
            problems.append(f"repository entry {index} has no name")
            continue
        if any(char in name for char in "*?["):
            problems.append(f"project {name} is a pattern, not one repository")
            continue
        if name.lower() in seen:
            problems.append(f"project {name} is listed twice")
            continue
        seen.add(name.lower())
        if not any(name_matches(pattern, name) for pattern in declared):
            problems.append(
                f"project {name} is not declared in the manifest beside it"
            )
            continue
        problems.extend(_field_problems(repo, name))
    return problems


def _parse_declaration(text):
    """The parsed declaration, with its version checked; None when unreadable."""
    try:
        doc = yaml.load(text, Loader=_DeclarationLoader)
    except yaml.YAMLError as exc:
        return None, [f"does not parse as YAML: {exc}"]
    if not isinstance(doc, dict):
        return None, ["is not a YAML mapping"]
    version = doc.get("version")
    problems = []
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        problems.append(f"version is {version!r}, not 1")
    return doc, problems


def _field_problems(repo, name):
    """Every problem with one repository's field list."""
    fields = repo.get("fields")
    if not isinstance(fields, list):
        return [f"project {name} has no fields list"]
    problems = []
    seen = set()
    for entry in fields:
        if not isinstance(entry, dict):
            problems.append(f"project {name} has a field entry that is not a mapping")
            continue
        field = entry.get("field")
        if not isinstance(field, str) or not field:
            problems.append(f"project {name} has a field entry with no field name")
            continue
        if field in seen:
            problems.append(f"project {name} lists field {field} twice")
            continue
        seen.add(field)
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            problems.append(f"project {name} field {field} has no reason")
    return problems


def main(argv):
    parser = argparse.ArgumentParser(
        description="Check a manifest's expected-drift declarations."
    )
    parser.add_argument("--manifest", required=True, help="the manifest they qualify")
    parser.add_argument(
        "--expected-drift",
        default=None,
        help="the declaration; default: expected-drift.yaml beside the manifest",
    )
    args = parser.parse_args(argv)

    explicit = args.expected_drift is not None
    path = args.expected_drift
    if not explicit:
        path = os.path.join(os.path.dirname(args.manifest), "expected-drift.yaml")
    try:
        manifest_text = read_text(args.manifest, "the manifest")
        if explicit and not path:
            raise CannotCheck("--expected-drift needs a value")
        if not os.path.exists(path):
            if explicit:
                raise CannotCheck(f"no such expected-drift file: {path}")
            print(f"ok: no expected-drift file beside {args.manifest}")
            return EXIT_CLEAN
        problems = check(read_text(path, "the expected-drift file"), manifest_text)
    except CannotCheck as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CANNOT_CHECK

    for problem in problems:
        print(f"problem: {path}: {problem}")
    if problems:
        return EXIT_PROBLEMS
    print(f"ok: {path} matches {args.manifest}")
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
