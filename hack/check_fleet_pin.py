#!/usr/bin/env python3
"""Check the fleet's pin agreement and its rendered refs.

Two pure checks, both text in and verdict out:

  agreement  every manifest's github.fullsend_ref equals every other's.
  refs       every rendered reusable-workflow reference carries the tag in
             its `# vX.Y.Z` comment, and (when the commit is known) the ref
             is that tag's commit. A hand-edited ref that no longer matches
             its tag fails.

`ref` prints one manifest's own github.fullsend_ref, for a caller that has
already proved agreement.

usage:
  check_fleet_pin.py agreement MANIFEST...
  check_fleet_pin.py ref MANIFEST
  check_fleet_pin.py refs --tag TAG [--commit SHA] PATH...

Exit status: 0 clean, 1 problems, 2 could not check.
"""

import argparse
from collections import Counter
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


def manifest_ref(text):
    """The manifest's github.fullsend_ref, or a ValueError naming why not."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"does not parse as YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError("does not parse as a manifest document")
    github = doc.get("github")
    ref = github.get("fullsend_ref") if isinstance(github, dict) else None
    if not isinstance(ref, str) or not ref or ref == "none":
        raise ValueError("github.fullsend_ref is missing")
    if not PIN_RE.match(ref):
        raise ValueError(f"github.fullsend_ref contains invalid characters: {ref!r}")
    return ref


def check_agreement(manifests):
    """Every manifest declares the same github.fullsend_ref; report all problems."""
    problems = []
    values = {}
    for path, text in manifests.items():
        try:
            values[path] = manifest_ref(text)
        except ValueError as exc:
            problems.append(f"{path}: {exc}")
    counts = Counter(values.values())
    if not counts:
        return problems
    most = max(counts.values())
    leaders = [ref for ref, count in counts.items() if count == most]
    if len(leaders) == 1:
        agreed = leaders[0]
        for path, ref in values.items():
            if ref == agreed:
                continue
            problems.append(
                f"{path}: github.fullsend_ref {ref} is not the agreed {agreed}"
            )
        return problems
    # No value has a majority, so every manifest is in disagreement.
    for path, ref in sorted(values.items()):
        problems.append(
            f"{path}: github.fullsend_ref {ref} is not shared by every manifest"
        )
    return problems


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

    ref_cmd = sub.add_parser("ref", help="print one manifest's fullsend_ref")
    ref_cmd.add_argument("manifest")

    agreement_cmd = sub.add_parser(
        "agreement", help="check that every manifest names the same ref"
    )
    agreement_cmd.add_argument("manifests", nargs="+")

    refs_cmd = sub.add_parser("refs", help="check rendered reusable-workflow refs")
    refs_cmd.add_argument("--tag", required=True)
    refs_cmd.add_argument("--commit", default=None)
    refs_cmd.add_argument("paths", nargs="+")

    args = parser.parse_args(argv)

    if args.command == "ref":
        try:
            with open(args.manifest, encoding="utf-8") as fh:
                print(manifest_ref(fh.read()))
        except (OSError, ValueError) as exc:
            print(f"error: {args.manifest}: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.command == "agreement":
        manifest_texts = {}
        for manifest in args.manifests:
            try:
                with open(manifest, encoding="utf-8") as fh:
                    manifest_texts[manifest] = fh.read()
            except (OSError, UnicodeDecodeError) as exc:
                print(f"error: {manifest}: {exc}", file=sys.stderr)
                return 2
        problems = check_agreement(manifest_texts)
        for problem in problems:
            print(f"  FAIL {problem}")
        print(
            f"checked {len(args.manifests)} manifest(s) for pin agreement, "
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
