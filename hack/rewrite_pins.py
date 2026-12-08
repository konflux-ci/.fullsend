#!/usr/bin/env python3
"""Move the fullsend pins that `fullsend repos install` does not write.

`repos install` renders its owned files from the release, so their pins move
with the install. These do not:

  uses      `uses: fullsend-ai/fullsend[/path]@<commit>  # <tag>` in a
            repo-owned workflow: the commit and the tag comment move together.
  version   the `version:` of a step that uses the
            `fullsend-ai/fullsend@<commit>` action.
  base      the `base:` pin of a local harness under `.fullsend/harness/`.
  image     the sandbox `image:` of a harness that has no `base:`.

Everything is discovered from the files, never from a maintained list. A path
`hack/fullsend_ownership.py` calls managed is refused here, without exception:
the preview renders those files, this tool never edits them.

usage:
  rewrite_pins.py CHECKOUT_DIR --tag TAG --commit SHA --sandbox-image REF

TAG and SHA are the fullsend release tag and the commit it resolves to;
REF is the sandbox image reference of the same release, fetched by the caller.
Nothing is fetched here, so the tool runs offline. It rewrites the pins in
place, prints a unified diff of what changed, and makes no commit.

A pin is malformed when it cannot be moved without guessing: an abbreviated
SHA, a mutable ref, a tag comment that disagrees with the ref, a missing tag
comment, or a base URL without its `#sha256=` integrity digest. A workflow
that mentions a fullsend `uses:` target in no shape this tool knows is
refused and named rather than skipped. Any malformed pin reports every
problem and rewrites nothing, so a failed check never leaves a half-moved
checkout.

An agents base is re-pointed at the release tag: fullsend publishes each
release tag to fullsend-ai/agents, and no agents commit is an input here. A
base already at the tag is converged, and the next release moves it again.

The `#sha256=` fragment of a harness base is a hash of the base file's
contents. This tool holds no contents, so it is preserved as written and the
CLI notes every such file; the caller that fetched the release must recompute
the digest (or run `fullsend agent update`) when the base changed.

Only the fleet sandbox image (`ghcr.io/fullsend-ai/fullsend-sandbox`) is
re-pinned. A no-base harness that pins another image, such as the code image
for its toolchain, is left alone.

Exit status: 0 nothing to do, 1 pins changed, 2 could not check (a malformed
pin, an unreadable checkout, or no way to tell which paths are managed).
"""

import argparse
import difflib
import os
import re
import sys
from typing import NamedTuple

import check_fleet_pin
import fullsend_ownership

WORKFLOW_DIR = ".github/workflows/"
HARNESS_DIR = ".fullsend/harness"
YAML_SUFFIXES = (".yml", ".yaml")
SANDBOX_IMAGE = "ghcr.io/fullsend-ai/fullsend-sandbox"

TAG_RE = check_fleet_pin.PIN_RE
FULL_SHA_RE = check_fleet_pin.FULL_SHA_RE
SHORT_SHA_RE = check_fleet_pin.SHORT_SHA_RE
COMMENT_RE = check_fleet_pin.COMMENT_RE
RELEASE_TAG_RE = re.compile(r"\Av[0-9]+\.[0-9]+\.[0-9]+\Z")

USES_RE = re.compile(
    r"""^\s*(?:-\s*)?uses\s*:\s*
        (?P<quote>['"]?)
        (?P<target>fullsend-ai/fullsend(?:/[^@\s'"]+)?)@
        (?P<ref>[^\s#'"]+)
        (?P=quote)
        (?P<rest>.*)$
    """,
    re.VERBOSE,
)
FULLSEND_USES_RE = re.compile(
    r"^\s*(?:-\s*)?uses\s*:\s*['\"]?fullsend-ai/fullsend(?:[/@\s'\"]|$)"
)
FOLDED_USES_RE = re.compile(r"^\s*(?:-\s*)?uses\s*:\s*[>|]")
ACTION_TARGET = "fullsend-ai/fullsend"
STEP_RE = re.compile(r"^(?P<indent>\s*)-\s")
VERSION_RE = re.compile(
    r"^(?P<prefix>\s*version:\s*)(?P<value>\S+)(?P<rest>\s*(?:#.*)?)$"
)

BASE_RE = re.compile(
    r"^(?P<prefix>base:\s*)(?P<quote>['\"]?)(?P<url>[^'\"\s]+)(?P=quote)"
    r"(?P<rest>\s*(?:#.*)?)$"
)
BASE_URL_RE = re.compile(
    r"\Ahttps://raw\.githubusercontent\.com/fullsend-ai/"
    r"(?P<repo>agents|fullsend)/(?P<ref>[^/]+)(?P<path>/[^#]*)#sha256="
    r"(?P<digest>[0-9a-f]{64})\Z"
)
IMAGE_RE = re.compile(
    r"^(?P<prefix>image:\s*)(?P<value>\S+)(?P<rest>\s*(?:#.*)?)$"
)


class Change(NamedTuple):
    """One rewritten line: what it was and what it became."""

    path: str
    kind: str
    line: int
    before: str
    after: str


class Result(NamedTuple):
    """New contents for every file, the changes made, and the problems."""

    contents: dict
    changes: list
    problems: list


class _File(NamedTuple):
    """One file's new text, changes and problems."""

    text: str
    changes: list
    problems: list


def rewrite(files, *, tag, commit, sandbox_image, managed=()):
    """Rewrite the pins in `{path: text}` and report what moved.

    `files` is the checkout's text keyed by repository-relative path. Every
    path is returned in `contents`; paths in `managed` are returned untouched.
    `changes` lists one Change per rewritten line, and `problems` names every
    pin that could not be moved. A file with a problem is returned unchanged.
    """
    managed = set(managed)
    contents, changes, problems = {}, [], []
    for path in sorted(files):
        text = files[path]
        if path in managed:
            contents[path] = text
            continue
        if path.startswith(WORKFLOW_DIR) and path.endswith(YAML_SUFFIXES):
            result = _rewrite_workflow(path, text, tag, commit)
        elif os.path.dirname(path) == HARNESS_DIR and path.endswith(
            YAML_SUFFIXES
        ):
            result = _rewrite_harness(path, text, tag, commit, sandbox_image)
        else:
            result = _File(text, [], [])
        if result.problems:
            problems.extend(result.problems)
            contents[path] = text
        else:
            contents[path] = result.text
            changes.extend(result.changes)
    return Result(contents, changes, problems)


def _rewrite_workflow(path, text, tag, commit):
    lines = text.splitlines(keepends=True)
    new_lines = list(lines)
    changes, problems = [], []
    for index, line in enumerate(lines):
        body = line.rstrip("\n")
        match = USES_RE.match(body)
        if not match:
            if FULLSEND_USES_RE.match(body):
                problems.append(_unpinned_uses(path, index))
            elif FOLDED_USES_RE.match(body) and _folded_mentions_fullsend(
                lines, index
            ):
                problems.append(_unpinned_uses(path, index))
            continue
        where = f"{path}:{index + 1}: {match.group('target')}"
        ref = match.group("ref")
        comment = COMMENT_RE.search(match.group("rest"))
        if not comment:
            problems.append(f"{where} has no rendered '# {tag}' comment")
            continue
        rendered = comment.group(1)
        if not FULL_SHA_RE.match(ref):
            problems.append(_ref_problem(where, ref, rendered))
            continue
        if not RELEASE_TAG_RE.match(rendered):
            problems.append(
                f"{where} is rendered as {rendered}, not a release tag"
            )
            continue
        new_body = _replace_uses(body, match, commit, tag)
        if new_body != body:
            new_lines[index] = new_body + _line_ending(line)
            changes.append(Change(path, "uses", index + 1, body, new_body))
        if match.group("target") == ACTION_TARGET:
            version_change, version_problem = _version_in_step(
                path, lines, index, tag
            )
            if version_problem:
                problems.append(version_problem)
            elif version_change:
                version_index = version_change.line - 1
                new_lines[version_index] = (
                    version_change.after + _line_ending(lines[version_index])
                )
                changes.append(version_change)
    return _File("".join(new_lines), changes, problems)


def _unpinned_uses(path, index):
    return (
        f"{path}:{index + 1}: a fullsend `uses:` that is not a pinned "
        "`fullsend-ai/fullsend[/path]@<commit> # <tag>` reference"
    )


def _folded_mentions_fullsend(lines, index):
    """Whether a folded/literal `uses:` block names the fullsend repo."""
    indent = _indent(lines[index])
    for line in lines[index + 1 :]:
        if not line.strip():
            continue
        if _indent(line) <= indent:
            return False
        if "fullsend-ai/fullsend" in line:
            return True
    return False


def _ref_problem(where, ref, rendered):
    if SHORT_SHA_RE.match(ref):
        return (
            f"{where} uses an abbreviated SHA {ref}; a pin needs the full commit"
        )
    if RELEASE_TAG_RE.match(ref) and ref != rendered:
        return f"{where} tag comment {rendered} disagrees with the ref {ref}"
    return f"{where} is pinned to the mutable ref {ref}, not a commit"


def _replace_uses(body, match, commit, tag):
    comment = COMMENT_RE.search(match.group("rest"))
    start = match.start("rest") + comment.start(1)
    end = match.start("rest") + comment.end(1)
    return (
        body[: match.start("ref")]
        + commit
        + body[match.end("ref") : start]
        + tag
        + body[end:]
    )


def _version_in_step(path, lines, uses_index, tag):
    """The `version:` line of the step holding `uses_index`, rewritten."""
    start, end = _step_bounds(lines, uses_index)
    for index in range(start, end):
        if index == uses_index:
            continue
        body = lines[index].rstrip("\n")
        match = VERSION_RE.match(body)
        if not match:
            continue
        quote, value = _unquote(match.group("value"))
        where = f"{path}:{index + 1}: version"
        if not RELEASE_TAG_RE.match(value):
            return None, f"{where} {value} is not a release tag"
        if value == tag:
            return None, None
        new_body = (
            match.group("prefix")
            + (quote or "")
            + tag
            + (quote or "")
            + match.group("rest")
        )
        return Change(path, "version", index + 1, body, new_body), None
    return None, None


def _step_bounds(lines, uses_index):
    """The first and last line of the list item holding `uses_index`."""
    uses_indent = _indent(lines[uses_index])
    start = uses_index
    for index in range(uses_index - 1, -1, -1):
        match = STEP_RE.match(lines[index].rstrip("\n"))
        if match and len(match.group("indent")) < uses_indent:
            start = index
            break
    step = STEP_RE.match(lines[start].rstrip("\n"))
    if not step:
        return start, len(lines)
    step_indent = len(step.group("indent"))
    for index in range(uses_index + 1, len(lines)):
        match = STEP_RE.match(lines[index].rstrip("\n"))
        if match and len(match.group("indent")) <= step_indent:
            return start, index
    return start, len(lines)


def _rewrite_harness(path, text, tag, commit, sandbox_image):
    lines = text.splitlines(keepends=True)
    base_index = next(
        (i for i, line in enumerate(lines) if BASE_RE.match(line.rstrip("\n"))),
        None,
    )
    if base_index is None:
        return _rewrite_image(path, lines, sandbox_image)
    return _rewrite_base(path, lines, base_index, tag, commit)


def _rewrite_base(path, lines, base_index, tag, commit):
    body = lines[base_index].rstrip("\n")
    match = BASE_RE.match(body)
    url = match.group("url")
    if not url.startswith("https://raw.githubusercontent.com/fullsend-ai/"):
        return _File("".join(lines), [], [])
    where = f"{path}:{base_index + 1}: base"
    parsed = BASE_URL_RE.match(url)
    if not parsed:
        return _File(
            "".join(lines),
            [],
            [
                f"{where} is not an integrity-pinned "
                "`https://raw.githubusercontent.com/fullsend-ai/<repo>/<commit>/"
                "<path>#sha256=<digest>` URL"
            ],
        )
    repo, ref = parsed.group("repo"), parsed.group("ref")
    comment = COMMENT_RE.search(match.group("rest"))
    rendered = comment.group(1) if comment else None
    target_ref, problem = _base_target(where, repo, ref, rendered, tag, commit)
    if problem:
        return _File("".join(lines), [], [problem])
    new_url = url[: parsed.start("ref")] + target_ref + url[parsed.end("ref") :]
    new_rest = match.group("rest")
    if comment and RELEASE_TAG_RE.match(rendered):
        new_rest = (
            new_rest[: comment.start()] + "# " + tag + new_rest[comment.end() :]
        )
    new_body = (
        match.group("prefix")
        + match.group("quote")
        + new_url
        + match.group("quote")
        + new_rest
    )
    if new_body == body:
        return _File("".join(lines), [], [])
    new_lines = list(lines)
    new_lines[base_index] = new_body + _line_ending(lines[base_index])
    return _File(
        "".join(new_lines),
        [Change(path, "base", base_index + 1, body, new_body)],
        [],
    )


def _base_target(where, repo, ref, rendered, tag, commit):
    """The ref a base URL moves to, or why it cannot move.

    An agents base follows the release tag, which the release publishes to
    both repositories; a fullsend base follows the commit. An agents base may
    already be at a tag and still move on the next release.
    """
    if repo == "agents":
        if not (FULL_SHA_RE.match(ref) or RELEASE_TAG_RE.match(ref)):
            return None, _ref_problem(where, ref, rendered or ref)
        if (
            RELEASE_TAG_RE.match(ref)
            and rendered
            and RELEASE_TAG_RE.match(rendered)
            and rendered != ref
        ):
            return None, f"{where} tag comment {rendered} disagrees with the ref {ref}"
        return tag, None
    if FULL_SHA_RE.match(ref):
        return commit, None
    return None, _ref_problem(where, ref, rendered or ref)


def _rewrite_image(path, lines, sandbox_image):
    for index, line in enumerate(lines):
        body = line.rstrip("\n")
        match = IMAGE_RE.match(body)
        if not match:
            continue
        quote, value = _unquote(match.group("value"))
        if not value.startswith(SANDBOX_IMAGE + "@") and not value.startswith(
            SANDBOX_IMAGE + ":"
        ):
            continue
        if value == sandbox_image:
            return _File("".join(lines), [], [])
        new_body = (
            match.group("prefix")
            + (quote or "")
            + sandbox_image
            + (quote or "")
            + match.group("rest")
        )
        new_lines = list(lines)
        new_lines[index] = new_body + _line_ending(line)
        return _File(
            "".join(new_lines),
            [Change(path, "image", index + 1, body, new_body)],
            [],
        )
    return _File("".join(lines), [], [])


def _unquote(value):
    """Split a YAML scalar's matching quotes (or None) from its value."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[0], value[1:-1]
    return None, value


def _indent(line):
    return len(line) - len(line.lstrip())


def _line_ending(line):
    return "\n" if line.endswith("\n") else ""


def _checkout_files(root):
    """The repo-relative workflows and harnesses to inspect, sorted."""
    paths = []
    workflows = os.path.join(root, WORKFLOW_DIR)
    for directory, dirnames, filenames in os.walk(workflows):
        dirnames[:] = sorted(name for name in dirnames if name != ".git")
        for name in sorted(filenames):
            if name.endswith(YAML_SUFFIXES):
                paths.append(os.path.relpath(os.path.join(directory, name), root))
    harnesses = os.path.join(root, HARNESS_DIR)
    if os.path.isdir(harnesses):
        for name in sorted(os.listdir(harnesses)):
            target = os.path.join(harnesses, name)
            if name.endswith(YAML_SUFFIXES) and os.path.isfile(target):
                paths.append(HARNESS_DIR + "/" + name)
    return paths


def _diff(path, before, after):
    return difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile="a/" + path,
        tofile="b/" + path,
        lineterm="",
    )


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
        help="sandbox image reference of the same release",
    )
    args = parser.parse_args(argv)

    if not os.path.isdir(args.checkout):
        print(f"error: {args.checkout}: not a directory", file=sys.stderr)
        return 2
    if not TAG_RE.match(args.tag):
        print(f"error: invalid release tag {args.tag!r}", file=sys.stderr)
        return 2
    if not FULL_SHA_RE.match(args.commit):
        print(
            f"error: {args.commit!r} is not a full 40-character commit",
            file=sys.stderr,
        )
        return 2
    if not args.sandbox_image or any(
        char.isspace() for char in args.sandbox_image
    ):
        print("error: --sandbox-image must be a non-empty reference", file=sys.stderr)
        return 2

    try:
        managed = fullsend_ownership.managed_paths(args.tag)
    except (OSError, ValueError) as exc:
        print(f"error: cannot list the release's managed paths: {exc}", file=sys.stderr)
        return 2

    files = {}
    for path in _checkout_files(args.checkout):
        try:
            with open(os.path.join(args.checkout, path), encoding="utf-8") as fh:
                files[path] = fh.read()
        except OSError as exc:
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

    for change in result.changes:
        if change.kind == "base":
            print(
                f"note: {change.path}:{change.line}: #sha256= kept; recompute "
                "it if the base file changed",
                file=sys.stderr,
            )

    changed = False
    for path in sorted({change.path for change in result.changes}):
        before, after = files[path], result.contents[path]
        try:
            with open(
                os.path.join(args.checkout, path), "w", encoding="utf-8"
            ) as fh:
                fh.write(after)
        except OSError as exc:
            print(f"error: {path}: {exc}", file=sys.stderr)
            return 2
        changed = True
        for line in _diff(path, before, after):
            print(line)
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
