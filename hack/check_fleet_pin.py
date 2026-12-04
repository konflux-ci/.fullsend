#!/usr/bin/env python3
"""Check the fleet to its one pin.

Two pure checks, both text in and verdict out:

  manifest  every manifest's github.fullsend_ref equals the pin.
  refs      every rendered reusable-workflow reference carries the pin tag
            in its `# vX.Y.Z` comment, and (when the pin commit is known) the
            ref is that tag's commit. A hand-edited ref that no longer matches
            its tag fails.

usage:
  check_fleet_pin.py pin PIN_FILE
  check_fleet_pin.py manifest PIN_FILE MANIFEST...
  check_fleet_pin.py refs --tag TAG [--commit SHA] PATH...

Exit status: 0 clean, 1 problems, 2 could not check.
"""

import argparse
import os
import re
import sys

import yaml

PIN_RE = re.compile(r"\A[a-zA-Z0-9._-]+\Z")
# uses: fullsend-ai/fullsend/.github/workflows/<file>@<ref>  # <tag>
# The value may be unquoted or wrapped in matching single/double quotes.
REF_RE = re.compile(
    r"""^\s*(?:-\s*)?uses:\s*
        (?P<quote>['"]?)
        (?P<target>fullsend-ai/fullsend/\.github/(?:workflows|actions)/[^@\s'"]+)@
        (?P<ref>[^\s#'"]+)
        (?P=quote)
        (?P<rest>.*)$
    """,
    re.VERBOSE,
)
COMMENT_RE = re.compile(r"#\s*(\S+)")
FULL_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40}\Z")
SHORT_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,39}\Z")
WORKFLOW_SUFFIXES = (".yml", ".yaml")


def read_pin(text):
    """The pin file is exactly one line holding the release tag."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("pin file is empty")
    if len(lines) > 1:
        raise ValueError("pin file must hold exactly one line")
    pin = lines[0]
    if not PIN_RE.match(pin):
        raise ValueError(f"pin contains invalid characters: {pin!r}")
    return pin


def check_manifest_text(text, pin):
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"does not parse as YAML: {exc}"]
    if not isinstance(doc, dict):
        return ["does not parse as a manifest document"]
    github = doc.get("github")
    ref = github.get("fullsend_ref") if isinstance(github, dict) else None
    if not isinstance(ref, str) or not ref:
        return [f"github.fullsend_ref is missing (fleet pin {pin})"]
    if ref != pin:
        return [f"github.fullsend_ref {ref} is not the fleet pin {pin}"]
    return []


def check_workflow_text(text, tag, commit, path="<text>"):
    problems = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = REF_RE.match(line)
        if not match:
            continue
        where = f"{path}:{lineno}: {match.group('target')}"
        comment = COMMENT_RE.search(match.group("rest"))
        if not comment:
            problems.append(f"{where} has no rendered '# {tag}' comment")
            continue
        rendered = comment.group(1)
        if rendered != tag:
            problems.append(
                f"{where} is rendered as {rendered}, not the fleet pin {tag}"
            )
            continue
        ref = match.group("ref")
        if FULL_SHA_RE.match(ref):
            if commit is None:
                problems.append(
                    f"{where} is pinned to {ref}; cannot verify it against the "
                    "fleet pin without the resolved commit"
                )
            elif ref.lower() != commit.lower():
                problems.append(
                    f"{where} is pinned to {ref}, not the fleet pin commit {commit}"
                )
        elif SHORT_SHA_RE.match(ref):
            problems.append(
                f"{where} uses an abbreviated SHA {ref}; a reusable-workflow "
                "reference needs the full commit"
            )
        elif commit is not None:
            problems.append(
                f"{where} is pinned to the mutable ref {ref}, not the fleet pin "
                f"commit {commit}"
            )
        elif ref != tag:
            problems.append(
                f"{where} is pinned to {ref}, neither the fleet pin tag {tag} "
                "nor its commit <unresolved>"
            )
    return problems


def workflow_files(path):
    if os.path.isdir(path):
        found = []
        for root, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(files):
                if name.endswith(WORKFLOW_SUFFIXES):
                    found.append(os.path.join(root, name))
        return found
    return [path]


def check_paths(paths, tag, commit):
    problems = []
    files = 0
    refs = 0
    for path in paths:
        for file in workflow_files(path):
            try:
                with open(file, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as exc:
                problems.append(f"{file}: cannot read: {exc}")
                continue
            files += 1
            refs += sum(1 for line in text.splitlines() if REF_RE.match(line))
            problems.extend(check_workflow_text(text, tag, commit, file))
    return problems, files, refs


def main(argv):
    parser = argparse.ArgumentParser(add_help=True)
    sub = parser.add_subparsers(dest="command", required=True)

    pin_cmd = sub.add_parser("pin", help="print the fleet pin from its file")
    pin_cmd.add_argument("pin_file")

    manifest_cmd = sub.add_parser("manifest", help="check manifests against the pin")
    manifest_cmd.add_argument("pin_file")
    manifest_cmd.add_argument("manifests", nargs="+")

    refs_cmd = sub.add_parser("refs", help="check rendered reusable-workflow refs")
    refs_cmd.add_argument("--tag", required=True)
    refs_cmd.add_argument("--commit", default=None)
    refs_cmd.add_argument("paths", nargs="+")

    args = parser.parse_args(argv)

    if args.command == "pin":
        try:
            with open(args.pin_file, encoding="utf-8") as fh:
                print(read_pin(fh.read()))
        except (OSError, ValueError) as exc:
            print(f"error: {args.pin_file}: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.command == "manifest":
        try:
            with open(args.pin_file, encoding="utf-8") as fh:
                pin = read_pin(fh.read())
        except (OSError, ValueError) as exc:
            print(f"error: {args.pin_file}: {exc}", file=sys.stderr)
            return 2
        problems = []
        for manifest in args.manifests:
            try:
                with open(manifest, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as exc:
                print(f"error: {manifest}: {exc}", file=sys.stderr)
                return 2
            for problem in check_manifest_text(text, pin):
                problems.append(f"{manifest}: {problem}")
        for problem in problems:
            print(f"  FAIL {problem}")
        print(
            f"checked {len(args.manifests)} manifest(s) against the fleet pin {pin}, "
            f"{len(problems)} problem(s)"
        )
        return 1 if problems else 0

    if not PIN_RE.match(args.tag):
        print(f"error: invalid pin tag {args.tag!r}", file=sys.stderr)
        return 2
    problems, files, refs = check_paths(args.paths, args.tag, args.commit)
    for problem in problems:
        print(f"  FAIL {problem}")
    summary = (
        f"checked {refs} reusable-workflow reference(s) in {files} file(s) "
        f"against the fleet pin {args.tag}, {len(problems)} problem(s)"
    )
    if refs == 0:
        summary += " (no fullsend reusable-workflow references found)"
    print(summary)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
