#!/usr/bin/env python3
"""Move the fullsend pins that `fullsend repos install` does not write.

`repos install` renders its owned files from the release, so their pins move
with the install. These do not:

  uses      `uses: fullsend-ai/fullsend[/path]@<commit>  # <tag>` on a job or
            a step in a repo-owned workflow: the commit and the tag comment
            move together.
  version   the `with.version` of a step that uses the
            `fullsend-ai/fullsend@<commit>` action.
  image     the sandbox `image:` of a harness under `.fullsend/harness/` or
            the deprecated `.fullsend/customized/harness/` overlay that has
            no `base:`.

A harness `base:` pin is deliberately not rewritten. That line carries the
agents ref *and* a `#sha256=` digest of the base file's contents; moving the
ref while keeping the digest produces a harness that fails its integrity
check. `fullsend agent update <name> [sha]` owns that move: it re-points the
ref and recomputes the digest in one call, and it pins the agents commit
rather than a mutable tag. Every base line found is reported (path and line)
so the caller knows to hand it to that command. A harness with a base is
returned byte-identical.

Everything is discovered from the files, never from a maintained list. The
files are composed as YAML and only the scalar spans holding a pin are
rewritten, so a quoted key, a flow mapping, or a `run: |` block cannot hide or
fake one. A file that does not parse is reported, never guessed at. A path
`release-facts managed-paths` calls managed is refused without exception: the
preview renders those files, this tool never edits them.

The CLI asks the pinned toolchain's `release-facts managed-paths` (which
reports `scaffold.CollectPerRepoInstallFiles`) which paths the release owns.
The caller must pass the binary built from the manifest's `fullsend_ref`;
without it this tool cannot tell a managed path from a user file and exits 2. A
caller that already holds the managed set can pass it to
`rewrite(..., managed=...)` and skip the lookup.

usage:
  rewrite_pins.py CHECKOUT_DIR --tag TAG --commit SHA --sandbox-image REF
                  --release-facts BINARY

BINARY must sit in a verified toolchain: hack/fleet.py records the release
revision beside every program it builds, and this tool requires that record to
name SHA before it trusts the managed set.

TAG and SHA are the fullsend release tag and the commit it resolves to; a
prerelease suffix is accepted, as `hack/build-fullsend.sh` accepts one. REF is
the digest-pinned fleet sandbox image of the same release, fetched by the
caller. Nothing is fetched here, so the tool runs offline. A symbolic link
under either scanned tree is refused rather than followed. It rewrites the
pins in place, prints a unified diff of what changed, and makes no commit.

A pin is malformed when it cannot be moved without guessing: an abbreviated
SHA, a mutable ref, a tag comment that disagrees with the ref, a missing tag
comment, or a `uses:` value that is not a pinned fullsend reference. Every
problem is reported and nothing is rewritten, so a failed check never leaves a
half-moved checkout.

Only the fleet sandbox image (`ghcr.io/fullsend-ai/fullsend-sandbox`) is
re-pinned. A no-base harness that pins another image, such as the code image
for its toolchain, is left alone.

An empty or comments-only workflow or harness file parses to no document: it
has no pins, so it is skipped rather than refused. A document that is present
but is not a mapping is still refused.

A run that finds only base lines reports them on stdout and exits 0: nothing
was changed by this tool. Exit status: 0 nothing to do (including a report-only
run), 1 pins changed, 2 could not check (a malformed pin, an unreadable or
unparseable checkout, or no way to tell which paths are managed).
"""

import argparse
import difflib
import os
import re
import stat
import subprocess
import sys
import tempfile
from typing import NamedTuple

import yaml

import check_fleet_pin

WORKFLOW_DIR = ".github/workflows/"
HARNESS_DIRS = (".fullsend/harness", ".fullsend/customized/harness")
YAML_SUFFIXES = (".yml", ".yaml")
SANDBOX_IMAGE = "ghcr.io/fullsend-ai/fullsend-sandbox"
SANDBOX_IMAGE_RE = re.compile(
    r"\A" + re.escape(SANDBOX_IMAGE) + r"@sha256:[0-9a-f]{64}\Z"
)

FULL_SHA_RE = check_fleet_pin.FULL_SHA_RE
SHORT_SHA_RE = check_fleet_pin.SHORT_SHA_RE
# The release grammar `hack/build-fullsend.sh` accepts: vX.Y.Z with an
# optional prerelease suffix.
TAG_RE = re.compile(r"\Av[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?\Z")

# The scalar value of a `uses:` has no line or comment, so
# check_fleet_pin.REF_RE (line-oriented, restricted to workflow/action paths)
# does not fit it. The tag comment must follow whitespace: `@sha# v1` is one
# scalar, not a reference and a comment.
USES_VALUE_RE = re.compile(
    r"\A(?P<target>fullsend-ai/fullsend(?:/[^@\s]+)?)@(?P<ref>[^\s#]+)\Z"
)
COMMENT_RE = re.compile(r"[ \t]+#[ \t]*(\S+)")


class CannotList(Exception):
    """The release facts cannot name the managed paths for this commit."""


class Change(NamedTuple):
    """One rewritten scalar: what it was and what it became."""

    path: str
    kind: str
    line: int
    before: str
    after: str


class Result(NamedTuple):
    """New contents, changes, base reports, and problems."""

    contents: dict
    changes: list
    reports: list
    problems: list


class _File(NamedTuple):
    """One file's new text, changes, base reports and problems."""

    text: str
    changes: list
    reports: list
    problems: list


class _Editor:
    """The scalar replacements for one file, applied from the end."""

    def __init__(self, path, text):
        self.path = path
        self.text = text
        self._starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                self._starts.append(index + 1)
        self._replacements = []
        self.changes = []
        self.reports = []
        self.problems = []

    def offset(self, mark):
        return self._starts[mark.line] + mark.column

    def raw(self, node):
        return self.text[self.offset(node.start_mark) : self.offset(node.end_mark)]

    def replace(self, node, value, kind):
        self.replace_span(
            self.offset(node.start_mark),
            self.offset(node.end_mark),
            value,
            kind,
            node.start_mark.line + 1,
        )

    def replace_span(self, start, end, value, kind=None, line=None):
        before = self.text[start:end]
        if before == value:
            return
        self._replacements.append((start, end, value))
        if kind is not None:
            self.changes.append(Change(self.path, kind, line, before, value))

    def trailing_comment(self, node):
        """The tag comment after a scalar, with its character span."""
        end = self.offset(node.end_mark)
        line_end = self.text.find("\n", end)
        if line_end == -1:
            line_end = len(self.text)
        match = COMMENT_RE.match(self.text[end:line_end])
        if not match:
            return None
        return match.group(1), (end + match.start(1), end + match.end(1))

    def problem(self, node, message):
        line = node.start_mark.line + 1
        self.problems.append(f"{self.path}:{line}: {message}")

    def result(self):
        text = self.text
        for start, end, value in sorted(self._replacements, reverse=True):
            text = text[:start] + value + text[end:]
        return text


def _scalar(editor, node, what):
    """The quoted form and value of a scalar node we intend to edit."""
    if not isinstance(node, yaml.ScalarNode):
        editor.problem(node, f"{what} is not a scalar")
        return None, None
    raw = editor.raw(node)
    quote, inner = _unquote(raw)
    if inner != node.value:
        editor.problem(node, f"{what} cannot be edited in place")
        return None, None
    return quote, inner


def _unquote(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[0], raw[1:-1]
    return "", raw


def _key(mapping, name):
    """The value node of a mapping key, whatever its YAML spelling."""
    if not isinstance(mapping, yaml.MappingNode):
        return None
    found = None
    for key, value in mapping.value:
        if isinstance(key, yaml.ScalarNode) and key.value == name:
            found = value
    return found


def _values(mapping, name):
    """Every value node for a key, including duplicate keys."""
    if not isinstance(mapping, yaml.MappingNode):
        return []
    return [
        value
        for key, value in mapping.value
        if isinstance(key, yaml.ScalarNode) and key.value == name
    ]


def _is_fullsend_target(value):
    return (
        value == "fullsend-ai/fullsend"
        or value.startswith("fullsend-ai/fullsend/")
        or value.startswith("fullsend-ai/fullsend@")
    )


def rewrite(files, *, tag, commit, sandbox_image, managed=()):
    """Rewrite the pins in `{path: text}` and report what moved.

    `files` is the checkout's text keyed by repository-relative path. Every
    path is returned in `contents`; paths in `managed` are returned untouched.
    `changes` lists one Change per rewritten scalar, and `problems` names every
    pin that could not be moved. A file with a problem is returned unchanged.
    """
    problems = _input_problems(tag, commit, sandbox_image)
    if problems:
        return Result(dict(files), [], [], problems)
    managed = set(managed)
    contents, changes, reports, problems = {}, [], [], []
    for path in sorted(files):
        text = files[path]
        if path in managed:
            contents[path] = text
            continue
        if path.startswith(WORKFLOW_DIR) and path.endswith(YAML_SUFFIXES):
            result = _rewrite_workflow(path, text, tag, commit)
        elif os.path.dirname(path) in HARNESS_DIRS and path.endswith(
            YAML_SUFFIXES
        ):
            result = _rewrite_harness(path, text, sandbox_image)
        else:
            result = _File(text, [], [], [])
        if result.problems:
            problems.extend(result.problems)
            contents[path] = text
        else:
            contents[path] = result.text
            changes.extend(result.changes)
            reports.extend(result.reports)
    return Result(contents, changes, reports, problems)


def _input_problems(tag, commit, sandbox_image):
    problems = []
    if not TAG_RE.match(tag):
        problems.append(f"release tag {tag!r} is not a vX.Y.Z[-suffix] tag")
    if not FULL_SHA_RE.match(commit):
        problems.append(f"commit {commit!r} is not a full 40-character commit")
    if not SANDBOX_IMAGE_RE.match(sandbox_image):
        problems.append(
            "sandbox image "
            f"{sandbox_image!r} is not a {SANDBOX_IMAGE}@sha256:<digest> "
            "reference"
        )
    return problems


def _compose(path, text):
    """The document's mapping node, or None when it has no document.

    An empty or comments-only file has no node and no problem; a document
    that is present but is not a mapping is a problem.
    """
    try:
        node = yaml.compose(text)
    except yaml.YAMLError as exc:
        return None, f"{path}: does not parse as YAML: {exc}"
    if node is None:
        return None, None
    if not isinstance(node, yaml.MappingNode):
        return None, f"{path}: is not a YAML mapping"
    return node, None


def _rewrite_workflow(path, text, tag, commit):
    node, problem = _compose(path, text)
    if problem:
        return _File(text, [], [], [problem])
    editor = _Editor(path, text)
    handled = set()
    jobs = _key(node, "jobs")
    if isinstance(jobs, yaml.MappingNode):
        for _, job in jobs.value:
            if not isinstance(job, yaml.MappingNode):
                continue
            uses = _key(job, "uses")
            if uses is not None:
                _move_uses(editor, uses, tag, commit, handled)
            steps = _key(job, "steps")
            if not isinstance(steps, yaml.SequenceNode):
                continue
            for step in steps.value:
                if not isinstance(step, yaml.MappingNode):
                    continue
                uses = _key(step, "uses")
                if uses is None:
                    continue
                target = _move_uses(editor, uses, tag, commit, handled)
                if target == "fullsend-ai/fullsend":
                    _move_version(editor, step, tag)
    _refuse_unhandled(editor, node, handled)
    return _File(
        editor.result() if not editor.problems else text,
        editor.changes,
        editor.reports,
        editor.problems,
    )


def _move_uses(editor, node, tag, commit, handled):
    """Rewrite a job or step `uses:` pin; return its target when moved."""
    if not isinstance(node, yaml.ScalarNode):
        editor.problem(node, "uses is not a scalar")
        return None
    if not _is_fullsend_target(node.value):
        return None
    handled.add(id(node))
    match = USES_VALUE_RE.match(node.value)
    if not match:
        editor.problem(
            node,
            "a fullsend `uses:` that is not a pinned "
            "`fullsend-ai/fullsend[/path]@<commit> # <tag>` reference",
        )
        return None
    target, ref = match.group("target"), match.group("ref")
    comment = editor.trailing_comment(node)
    if comment is None:
        editor.problem(node, f"{target} has no rendered '# {tag}' comment")
        return None
    rendered, comment_span = comment
    if not FULL_SHA_RE.match(ref):
        editor.problem(node, _ref_problem(target, ref, rendered))
        return None
    if not TAG_RE.match(rendered):
        editor.problem(
            node, f"{target} is rendered as {rendered}, not a release tag"
        )
        return None
    quote, inner = _scalar(editor, node, target)
    if inner is None:
        return None
    end = editor.offset(node.end_mark)
    new_value = (
        quote
        + inner[: match.start("ref")]
        + commit
        + inner[match.end("ref") :]
        + quote
        + editor.text[end : comment_span[0]]
        + tag
    )
    editor.replace_span(
        editor.offset(node.start_mark),
        comment_span[1],
        new_value,
        "uses",
        node.start_mark.line + 1,
    )
    return target


def _move_version(editor, step, tag):
    with_node = _key(step, "with")
    version = _key(with_node, "version")
    if version is None:
        return
    where = "version"
    quote, inner = _scalar(editor, version, where)
    if inner is None:
        return
    if not TAG_RE.match(inner):
        editor.problem(version, f"{where} {inner} is not a release tag")
        return
    if inner != tag:
        editor.replace(version, quote + tag + quote, "version")


def _ref_problem(target, ref, rendered):
    if SHORT_SHA_RE.match(ref):
        return f"{target} uses an abbreviated SHA {ref}; a pin needs the full commit"
    if TAG_RE.match(ref) and ref != rendered:
        return f"{target} tag comment {rendered} disagrees with the ref {ref}"
    return f"{target} is pinned to the mutable ref {ref}, not a commit"


def _refuse_unhandled(editor, node, handled, seen=None):
    """Refuse a fullsend `uses:` in a place this tool does not rewrite."""
    if seen is None:
        seen = set()
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if (
                isinstance(key, yaml.ScalarNode)
                and key.value == "uses"
                and isinstance(value, yaml.ScalarNode)
                and _is_fullsend_target(value.value)
                and id(value) not in handled
            ):
                editor.problem(
                    value,
                    "a fullsend `uses:` outside a job or step, which this "
                    "tool does not rewrite",
                )
            _refuse_unhandled(editor, value, handled, seen)
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            _refuse_unhandled(editor, value, handled, seen)


def _rewrite_harness(path, text, sandbox_image):
    node, problem = _compose(path, text)
    if problem:
        return _File(text, [], [], [problem])
    editor = _Editor(path, text)
    bases = _values(node, "base")
    if bases:
        for base in bases:
            editor.reports.append(
                f"{path}:{base.start_mark.line + 1}: base pin; not moved here, "
                "fullsend agent update <agent> <agents-sha> owns it"
            )
    else:
        image = _key(node, "image")
        if image is not None:
            _move_image(editor, image, sandbox_image)
    return _File(
        editor.result() if not editor.problems else text,
        editor.changes,
        editor.reports,
        editor.problems,
    )


def _move_image(editor, node, sandbox_image):
    quote, value = _scalar(editor, node, "image")
    if value is None:
        return
    if not value.startswith(SANDBOX_IMAGE + "@") and not value.startswith(
        SANDBOX_IMAGE + ":"
    ):
        return
    if value != sandbox_image:
        editor.replace(node, quote + sandbox_image + quote, "image")


def _checkout_files(root):
    """The repo-relative workflows and harnesses to inspect, and symlinks."""
    paths, problems = [], []

    def reject_link(path):
        problems.append(f"{path}: is a symbolic link; refusing to follow it")

    workflows = os.path.join(root, WORKFLOW_DIR)
    if os.path.islink(workflows.rstrip("/")):
        reject_link(WORKFLOW_DIR.rstrip("/"))
    elif os.path.isdir(workflows):
        for directory, dirnames, filenames in os.walk(workflows, onerror=_raise):
            for name in sorted(dirnames):
                if os.path.islink(os.path.join(directory, name)):
                    reject_link(os.path.relpath(os.path.join(directory, name), root))
            dirnames[:] = sorted(name for name in dirnames if name != ".git")
            for name in sorted(filenames):
                if not name.endswith(YAML_SUFFIXES):
                    continue
                full = os.path.join(directory, name)
                if os.path.islink(full):
                    reject_link(os.path.relpath(full, root))
                    continue
                paths.append(os.path.relpath(full, root))
    for harness_dir in HARNESS_DIRS:
        harnesses = os.path.join(root, harness_dir)
        if os.path.islink(harnesses):
            reject_link(harness_dir)
        elif os.path.isdir(harnesses):
            for name in sorted(os.listdir(harnesses)):
                full = os.path.join(harnesses, name)
                if not name.endswith(YAML_SUFFIXES) or not os.path.isfile(full):
                    continue
                if os.path.islink(full):
                    reject_link(harness_dir + "/" + name)
                    continue
                paths.append(harness_dir + "/" + name)
    return paths, problems


def _raise(error):
    raise error


def _diff(path, before, after):
    return difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile="a/" + path,
        tofile="b/" + path,
        lineterm="",
    )


def _write_all(contents):
    """Stage every file, then replace the originals; write nothing on error."""
    staged = []
    try:
        for path, text in contents:
            target = path
            directory = os.path.dirname(target) or "."
            descriptor, temporary = tempfile.mkstemp(
                dir=directory, prefix=".rewrite-pins-"
            )
            staged.append((temporary, target))
            with os.fdopen(
                descriptor, "w", encoding="utf-8", newline=""
            ) as handle:
                handle.write(text)
            os.chmod(temporary, stat.S_IMODE(os.stat(target).st_mode))
    except OSError:
        for temporary, _ in staged:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        raise
    for temporary, target in staged:
        os.replace(temporary, target)


def _managed_paths(binary, commit):
    """The managed paths, from a facts binary built from `commit`.

    `hack/fleet.py` records the release revision beside every program it
    builds. Requiring that record to name `commit` keeps the set this tool
    refuses bound to the release it is told to write, which is what the
    scaffold read it replaced was bound to. A binary from another release
    could omit a path that commit manages and let the rewriter edit it.
    """
    record = os.path.join(
        os.path.dirname(os.path.abspath(binary)), "fullsend-source-revision"
    )
    try:
        with open(record, encoding="utf-8") as handle:
            built = handle.read().strip()
    except OSError as exc:
        raise CannotList(f"cannot read the revision beside {binary}: {exc}") from exc
    if built.lower() != commit.lower():
        raise CannotList(
            f"the release facts at {binary} were built from "
            f"{built or 'no revision'}, not {commit}"
        )
    try:
        result = subprocess.run(
            [binary, "managed-paths"], capture_output=True, text=True
        )
    except OSError as exc:
        raise CannotList(str(exc)) from exc
    if result.returncode != 0:
        raise CannotList((result.stderr or result.stdout).strip())
    return result.stdout.splitlines()


def main(argv):
    parser = argparse.ArgumentParser(
        description="Move the fullsend pins that repos install does not write"
    )
    parser.add_argument("checkout", help="checkout of the repository to rewrite")
    parser.add_argument("--tag", required=True, help="fullsend release tag")
    parser.add_argument("--commit", required=True, help="commit the tag resolves to")
    parser.add_argument(
        "--sandbox-image",
        required=True,
        help="digest-pinned sandbox image of the same release",
    )
    parser.add_argument(
        "--release-facts",
        required=True,
        help="the pinned toolchain's release-facts binary",
    )
    args = parser.parse_args(argv)

    if not os.path.isdir(args.checkout):
        print(f"error: {args.checkout}: not a directory", file=sys.stderr)
        return 2
    problems = _input_problems(args.tag, args.commit, args.sandbox_image)
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 2

    try:
        managed = _managed_paths(args.release_facts, args.commit)
    except CannotList as exc:
        print(
            f"error: cannot list the release's managed paths: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        paths, problems = _checkout_files(args.checkout)
    except OSError as exc:
        print(f"error: cannot inspect the checkout: {exc}", file=sys.stderr)
        return 2
    if problems:
        for problem in problems:
            print(f"  FAIL {problem}", file=sys.stderr)
        return 2

    files = {}
    for path in paths:
        try:
            with open(
                os.path.join(args.checkout, path),
                encoding="utf-8",
                newline="",
            ) as handle:
                files[path] = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: {path}: {exc}", file=sys.stderr)
            return 2

    result = rewrite(
        files,
        tag=args.tag,
        commit=args.commit,
        sandbox_image=args.sandbox_image,
        managed=managed,
    )
    if result.problems:
        for problem in result.problems:
            print(f"  FAIL {problem}", file=sys.stderr)
        return 2

    for report in result.reports:
        print(report)

    changed = sorted(
        path
        for path in {change.path for change in result.changes}
        if files[path] != result.contents[path]
    )
    if not changed:
        return 0
    try:
        _write_all(
            [
                (os.path.join(args.checkout, path), result.contents[path])
                for path in changed
            ]
        )
    except OSError as exc:
        print(f"error: writing the checkout: {exc}", file=sys.stderr)
        return 2
    for path in changed:
        for line in _diff(path, files[path], result.contents[path]):
            print(line)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
