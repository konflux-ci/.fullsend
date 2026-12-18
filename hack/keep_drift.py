#!/usr/bin/env python3
"""Apply a manifest's shim-policy declarations to the release's render.

`fullsend repos install` renders every managed file from the manifest. Two
things those files carry cannot be declared there yet: the GitHub runner image
(`config.DefaultGHRunner` is compiled in, fullsend-ai/fullsend#10015) and the
shim's `on:` block (template-owned). A repository that deliberately differs
declares it in `shim-policy.yaml` beside its manifest, and this fix-up applies
the declaration after install:

  the shim's parameterised runs-on slot   -> `runs_on`
  every parameterised runner_image slot   -> `runner_image`
  the shim's `on:` mapping                -> `events`, with the release's
                                             `types:` kept for each event

Only the declared values are rewritten. A repository with no policy entry is
left byte-identical, a template literal (the fork stub's `ubuntu-latest`) is
not a parameterised slot and is never touched, and a slot or event the render
cannot map stops the fix-up instead of passing silently.

Each policy entry names one managed file. `apply_policy` is the pure seam:
rendered files and a repository's entries in, the files after the declarations
plus the paths that changed out.
"""

import argparse
import importlib.util
import os
import re
import stat
import subprocess
import sys
from typing import NamedTuple

import check_fleet_pin
import check_shim_policy
import fullsend_ownership


def run_command(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


SHIM_PATH = check_shim_policy.SHIM_PATH
POLICY_FILE = check_shim_policy.POLICY_FILE
EXPECTED_FILE = check_shim_policy.EXPECTED_FILE
REMOVAL_MARKER = "install would remove"

RUNNER_LINE = re.compile(r"^(\s*)(runner_image|runs-on):[ \t]+(\S+)[ \t]*$")
RUNNER_KEY = re.compile(r"^\s*runs-on:")
IMAGE_KEY = re.compile(r"^\s*runner_image:")
EVENT_LINE = re.compile(r"^  ([A-Za-z_][A-Za-z0-9_-]*):")
ON_LINE = "on:"


class CannotKeep(Exception):
    """A declaration or render this fix-up cannot map."""


class PolicyEntry(NamedTuple):
    """One file's declared differences for a repository."""

    name: str
    file: str
    runs_on: str | None = None
    runner_image: str | None = None
    events: tuple[str, ...] | None = None


def apply_policy(rendered, entries):
    """Apply a repository's file entries to the rendered managed files.

    `entries` is one `PolicyEntry` or a list; None or empty means no policy.
    Returns `(files, changed)`: every rendered path with the declarations
    applied, and the sorted paths whose bytes changed. The release default is
    read from the untouched render so per-file entries do not change it.
    """
    files = dict(rendered)
    if not entries:
        return files, []
    if isinstance(entries, PolicyEntry):
        entries = [entries]
    default = None
    if any(entry.runs_on or entry.runner_image for entry in entries):
        default = _default_runner(rendered)
    changed = set()
    for entry in entries:
        files, touched = _apply_entry(files, entry, default)
        changed.update(touched)
    return files, sorted(changed)


def _apply_entry(files, entry, default):
    if entry.file not in files:
        raise CannotKeep(
            f"{entry.name} declares {entry.file}, which the render does not manage"
        )
    text = files[entry.file]
    rewritten = text
    if entry.runner_image:
        rewritten, slots = _rewrite_runner_images(
            rewritten, entry.runner_image, default
        )
        if slots == 0:
            raise CannotKeep(
                f"{entry.name} declares runner_image {entry.runner_image!r} but "
                f"{entry.file} has no parameterised runner_image slot"
            )
    if entry.runs_on:
        rewritten, slots = _rewrite_runners(rewritten, entry.runs_on, default)
        if slots == 0:
            raise CannotKeep(
                f"{entry.name} declares runs_on {entry.runs_on!r} but "
                f"{entry.file} has no parameterised runs-on slot"
            )
    if entry.events:
        if entry.file != SHIM_PATH:
            raise CannotKeep(f"events applies only to {SHIM_PATH}")
        rewritten = _narrow_events(rewritten, entry.events)
    if rewritten == text:
        return files, []
    files[entry.file] = rewritten
    return files, [entry.file]


def load_entries(manifest, repo):
    """The policy entries for `repo`; refuses an unpaired policy."""
    directory = os.path.dirname(manifest)
    policy_path = os.path.join(directory, POLICY_FILE)
    policy_text = _read_or_none(policy_path)
    expected_text = _read_or_none(os.path.join(directory, EXPECTED_FILE))
    if policy_text is None and expected_text is None:
        return []
    with open(manifest, encoding="utf-8") as handle:
        manifest_text = handle.read()
    problems = check_shim_policy.check(manifest_text, policy_text, expected_text)
    if problems:
        raise CannotKeep(f"{policy_path}: " + "; ".join(problems))
    if policy_text is None:
        return []
    doc, _ = check_shim_policy.parse_policy(policy_text)
    if doc is None:
        raise CannotKeep(f"{policy_path}: is not a policy document")
    entries = []
    for entry in doc.get("repos") or []:
        if (entry.get("name") or "").lower() != repo.lower():
            continue
        events = entry.get("events")
        entries.append(
            PolicyEntry(
                repo,
                entry.get("file"),
                entry.get("runs_on"),
                entry.get("runner_image"),
                tuple(events) if events is not None else None,
            )
        )
    return entries


def keep_drift(
    manifest,
    repo,
    checkout,
    run=run_command,
    out=print,
    render=None,
    renderer_dir=None,
):
    """Enforce the policy on one checkout; return the converge decision.

    The decision is `("close", "nothing-to-deliver")` when the checkout's tree
    matches the default branch after the declarations are applied, and
    `("leave-open", "kept-differences")` when anything remains to merge. Only
    the declared files that differ from the checkout are written, and nothing
    is deleted.
    """
    require_checkout(checkout, repo, run)
    try:
        entries = load_entries(manifest, repo)
    except (OSError, UnicodeDecodeError, check_shim_policy.CannotCheck) as exc:
        raise CannotKeep(f"cannot read the shim policy: {exc}") from exc
    if not entries:
        out(f"{repo}: no shim-policy entry; left untouched")
    render = render or (
        lambda path, name, branch: render_managed(
            path, name, branch, run, out, renderer_dir
        )
    )
    try:
        rendered = render(manifest, repo, checkout)
        if isinstance(rendered, tuple):
            rendered, _ = rendered
    except SystemExit as exc:
        raise CannotKeep(str(exc.code)) from None
    except (OSError, UnicodeDecodeError, check_shim_policy.CannotCheck) as exc:
        raise CannotKeep(str(exc)) from exc
    for entry in entries:
        if entry.events and SHIM_PATH in rendered:
            for event in undeclared_events(rendered[SHIM_PATH], entry.events):
                out(f"{SHIM_PATH}: release event {event} is not declared; dropped")
    files, _ = apply_policy(rendered, entries)
    write_updates(checkout, files, sorted({entry.file for entry in entries}), out=out)
    if _tree_matches_default(checkout, run):
        out(f"{repo}: the kept tree equals the default branch")
        return "close", "nothing-to-deliver"
    return "leave-open", "kept-differences"


def require_renderer(manifest, run=run_command, renderer_dir=None):
    """Refuse when the toolchain's renderer is not the manifest's release."""
    try:
        _, _, _, directory = _release_inputs(manifest, run, renderer_dir)
    except (OSError, UnicodeDecodeError, check_shim_policy.CannotCheck) as exc:
        raise CannotKeep(f"cannot read the shim policy: {exc}") from exc
    return directory


def require_targets(
    manifest, repo, checkout, run=run_command, out=print, renderer_dir=None
):
    """Refuse a policy the pinned render cannot satisfy, before install."""
    try:
        entries = load_entries(manifest, repo)
    except (OSError, UnicodeDecodeError, check_shim_policy.CannotCheck) as exc:
        raise CannotKeep(f"cannot read the shim policy: {exc}") from exc
    if not entries:
        return
    try:
        rendered, _ = render_managed(
            manifest, repo, checkout, run, out, renderer_dir
        )
    except SystemExit as exc:
        raise CannotKeep(str(exc.code)) from None
    except (OSError, UnicodeDecodeError, check_shim_policy.CannotCheck) as exc:
        raise CannotKeep(str(exc)) from exc
    missing = sorted({entry.file for entry in entries if entry.file not in rendered})
    if missing:
        raise CannotKeep(
            f"{repo}: shim-policy names {', '.join(missing)}, which the release "
            "render does not produce (is the Jira poller disabled?)"
        )
    apply_policy(rendered, entries)


def _release_inputs(manifest, run=run_command, renderer_dir=None):
    with open(manifest, encoding="utf-8") as handle:
        text = handle.read()
    try:
        tag = check_fleet_pin.manifest_ref(text)
    except ValueError as exc:
        raise CannotKeep(f"{manifest}: {exc}") from exc
    preview = _preview()
    directory = _renderer_install(
        preview, [renderer_dir] if renderer_dir else []
    )
    commit = _resolve_commit(preview, tag, run)
    try:
        preview.require_renderer_revision(commit)
    except SystemExit as exc:
        raise CannotKeep(str(exc.code)) from None
    except OSError as exc:
        raise CannotKeep(f"cannot read the renderer's revision: {exc}") from exc
    return preview, tag, commit, directory


def _resolve_commit(preview, tag, run):
    """The release commit, resolved locally or from the release remote."""
    try:
        return preview.resolve_ref(tag)
    except SystemExit:
        pass
    remote = run(
        [
            "git",
            "ls-remote",
            "https://github.com/fullsend-ai/fullsend",
            f"refs/tags/{tag}^{{}}",
            f"refs/tags/{tag}",
        ]
    )
    if remote.returncode != 0:
        raise CannotKeep(
            f"cannot resolve {tag} locally or on the release remote: "
            f"{remote.stderr.strip()}"
        )
    peeled = None
    plain = None
    for line in remote.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        if parts[1] == f"refs/tags/{tag}^{{}}":
            peeled = parts[0]
        elif parts[1] == f"refs/tags/{tag}":
            plain = parts[0]
    commit = peeled or plain
    if commit is None or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise CannotKeep(f"the release remote has no tag {tag}")
    source = os.path.expanduser(
        os.environ.get("FULLSEND_SRC", fullsend_ownership.DEFAULT_FULLSEND_SRC)
    )
    present = run(["git", "-C", source, "cat-file", "-e", f"{commit}^{{commit}}"])
    if present.returncode != 0:
        raise CannotKeep(
            f"{tag} resolves to {commit[:12]}, but that commit is not in {source}; "
            f"fetch it into the release checkout"
        )
    return commit


_PREVIEW = None


def _preview():
    """The preview engine, imported the way its own tests import it."""
    global _PREVIEW
    if _PREVIEW is None:
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "preview-change.py"
        )
        spec = importlib.util.spec_from_file_location("preview_change", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PREVIEW = module
    return _PREVIEW


def _managed_paths(preview):
    """The release's own install set, from the facts beside the renderer."""
    try:
        return preview.fact("managed-paths").splitlines()
    except SystemExit as exc:
        raise CannotKeep(str(exc.code)) from None


def render_managed(manifest, repo, checkout, run, out, renderer_dir=None):
    """Render the managed set from the manifest's release, as install would.

    Returns `(files, removals)`: the bytes install would write for each managed
    path, and the managed paths install would delete. The fix-up deletes
    nothing, so callers carry the removals as a report instead.
    """
    preview, tag, commit, _ = _release_inputs(manifest, run, renderer_dir)
    managed = _managed_paths(preview)
    rendered_config = preview.run(
        preview.renderer_command("render", [manifest, repo])
    )
    present = {}
    for path in managed:
        try:
            with open(os.path.join(checkout, path), encoding="utf-8") as handle:
                present[path] = handle.read()
        except FileNotFoundError:
            present[path] = None
    rendered = {}
    removals = []
    for path, action in preview.plan(managed, rendered_config, present):
        if action == preview.LEAVE_ALONE:
            out(f"{repo}: {path} exists but is not managed by fullsend; left alone")
            continue
        if action == preview.REMOVE:
            out(f"{repo}: {REMOVAL_MARKER} {path}; this fix-up deletes nothing")
            removals.append(path)
            continue
        rendered[path] = preview.render_file(
            path, rendered_config, present.get(path), manifest, repo, commit, tag
        )
    return rendered, removals


def _renderer_install(preview, directories=()):
    """Bind every render subprocess to one complete, verified installation."""
    problems = []
    for directory in directories:
        binary = os.path.join(directory, "config-renderer")
        record = os.path.join(directory, "fullsend-source-revision")
        if not os.path.exists(binary) or not os.path.exists(record):
            continue
        try:
            _verify_renderer_dir(directory)
        except CannotKeep as exc:
            problems.append(str(exc))
            continue
        preview.RENDERER_BINARY = binary
        return directory
    if problems:
        raise CannotKeep("no usable renderer installation: " + "; ".join(problems))
    raise CannotKeep("the pinned toolchain carries no verified renderer")


def _verify_renderer_dir(directory):
    """Refuse a renderer installation another user could read or modify."""
    _require_operator_file(directory, directory=True)
    _require_operator_file(os.path.join(directory, "config-renderer"), execute=True)
    _require_operator_file(os.path.join(directory, "release-facts"), execute=True)
    _require_operator_file(os.path.join(directory, "fullsend-source-revision"))


def _require_operator_file(path, directory=False, execute=False):
    if os.path.islink(path):
        raise CannotKeep(f"{path} is a symlink; the toolchain must own it")
    try:
        info = os.stat(path)
    except OSError as exc:
        raise CannotKeep(f"cannot read {path}: {exc}") from exc
    if info.st_uid != os.getuid():
        raise CannotKeep(f"{path} is not owned by this user")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise CannotKeep(f"{path} is not a directory")
    if not directory and not stat.S_ISREG(info.st_mode):
        raise CannotKeep(f"{path} is not a regular file")
    if info.st_mode & (0o077 if directory else 0o022):
        if directory:
            raise CannotKeep(f"{path} is not private to this user")
        raise CannotKeep(f"{path} is writable by other users")
    if execute and not os.access(path, os.X_OK):
        raise CannotKeep(f"{path} is not executable")


def _read_or_none(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _tree_matches_default(checkout, run):
    """True when the checkout's tree equals the remote default's current commit."""
    ref = _default_commit(checkout, run)
    diff = run(["git", "-C", checkout, "diff", "--quiet", ref, "--"])
    if diff.returncode not in (0, 1):
        raise CannotKeep(
            f"cannot diff {checkout} against {ref}: {diff.stderr.strip()}"
        )
    if diff.returncode:
        return False
    untracked = run(
        ["git", "-C", checkout, "ls-files", "--others", "--exclude-standard"]
    )
    if untracked.returncode != 0:
        raise CannotKeep(f"cannot inspect {checkout}: {untracked.stderr.strip()}")
    if untracked.stdout.strip():
        return False
    unmerged = run(["git", "-C", checkout, "ls-files", "--unmerged"])
    if unmerged.returncode != 0:
        raise CannotKeep(f"cannot inspect {checkout}: {unmerged.stderr.strip()}")
    return not unmerged.stdout.strip()


def require_checkout(checkout, repo, run=run_command):
    """Refuse a checkout whose origin does not name `repo`."""
    result = run(["git", "-C", checkout, "remote", "get-url", "origin"])
    url = result.stdout.strip()
    if result.returncode != 0 or not url:
        raise CannotKeep(f"{checkout} has no origin remote naming {repo}")
    tail = "/".join(re.split(r"[:/]", url.rstrip("/").removesuffix(".git"))[-2:])
    if tail.lower() != repo.lower():
        raise CannotKeep(f"{checkout}'s origin is {url}, not {repo}")


def _default_commit(checkout, run):
    """The commit the remote's default branch currently points at."""
    remote = run(["git", "-C", checkout, "ls-remote", "--symref", "origin", "HEAD"])
    if remote.returncode != 0:
        raise CannotKeep(
            f"cannot read {checkout}'s remote default: {remote.stderr.strip()}"
        )
    commit = None
    for line in remote.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[1] == "HEAD" and not line.startswith("ref: "):
            commit = parts[0]
    if commit is None or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise CannotKeep(f"cannot establish {checkout}'s remote default commit")
    present = run(["git", "-C", checkout, "cat-file", "-e", f"{commit}^{{commit}}"])
    if present.returncode != 0:
        raise CannotKeep(
            f"the remote default commit {commit[:12]} is not in {checkout}; "
            "fetch it and rerun so the close verdict compares with the current base"
        )
    return commit


def write_updates(checkout, files, changed, out=print, announce="applied the policy"):
    """Write the changed rendered files into the checkout; delete nothing."""
    root = os.path.realpath(checkout)
    written = []
    for path in changed:
        target = os.path.join(root, path)
        real = os.path.realpath(target)
        if os.path.commonpath([real, root]) != root:
            raise CannotKeep(f"{path}: resolves outside {checkout}")
        if os.path.islink(target):
            raise CannotKeep(f"{path}: is a symlink")
        if os.path.exists(target) and not os.path.isfile(target):
            raise CannotKeep(f"{path}: is not a regular file")
        if os.path.exists(real):
            with open(real, encoding="utf-8") as handle:
                if handle.read() == files[path]:
                    continue
        os.makedirs(os.path.dirname(real), exist_ok=True)
        with open(real, "w", encoding="utf-8") as handle:
            handle.write(files[path])
        out(f"{path}: {announce}")
        written.append(path)
    return written


def _default_runner(files):
    """The runner the release compiles in, as the render shows it.

    Every `runner_image:` slot in the release's callers is filled from
    `config.DefaultGHRunner`, so the rendered value is that default. The
    shim's `runs-on:` carries the same value; a template literal such as the
    fork stub's `ubuntu-latest` does not.
    """
    values = {
        match.group(3)
        for text in files.values()
        for line in text.splitlines()
        if (match := RUNNER_LINE.match(line)) and match.group(2) == "runner_image"
    }
    if len(values) != 1:
        raise CannotKeep(
            "cannot tell the release's default runner from the render: "
            f"{sorted(values) or 'no runner_image slot'}"
        )
    return values.pop()


def _rewrite_runner_images(text, runner, default):
    """Set every parameterised runner_image slot to `runner`; count them."""
    lines = []
    slots = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n")
        match = RUNNER_LINE.match(body)
        if match is None:
            if IMAGE_KEY.match(body):
                raise CannotKeep(f"cannot map runner image {body.strip()!r}")
            lines.append(line)
            continue
        indent, key, value = match.groups()
        if key != "runner_image" or value != default:
            lines.append(line)
            continue
        lines.append(f"{indent}{key}: {runner}\n")
        slots += 1
    return "".join(lines), slots


def _rewrite_runners(text, runner, default):
    """Set the shim's parameterised runs-on slot; return the count.

    `runner_image:` is a reusable-workflow input, not a job runner; it stays as
    the release renders it. A `runs-on:` this tool cannot parse is refused.
    """
    lines = []
    slots = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n")
        match = RUNNER_LINE.match(body)
        if match is None:
            if RUNNER_KEY.match(body):
                raise CannotKeep(f"cannot map runner slot {body.strip()!r}")
            lines.append(line)
            continue
        indent, key, value = match.groups()
        if key != "runs-on" or value != default:
            lines.append(line)
            continue
        lines.append(f"{indent}{key}: {runner}\n")
        slots += 1
    return "".join(lines), slots


def _on_segments(text):
    """The shim's top-level `on:` lines, split into one segment per event."""
    lines = text.splitlines(keepends=True)
    start = next(
        (index for index, line in enumerate(lines) if line.rstrip("\n") == ON_LINE),
        None,
    )
    if start is None:
        raise CannotKeep(f"cannot map {SHIM_PATH}: no top-level on: mapping")
    end = start + 1
    while end < len(lines) and (
        not lines[end].strip() or lines[end].startswith((" ", "\t", "#"))
    ):
        end += 1
    segments = {}
    order = []
    current = None
    for line in lines[start + 1:end]:
        match = EVENT_LINE.match(line)
        if match:
            current = match.group(1)
            order.append(current)
            segments[current] = [line]
        elif current is not None:
            segments[current].append(line)
    if not segments:
        raise CannotKeep(f"cannot map {SHIM_PATH}: on: is not an event mapping")
    return lines, start, end, segments, order


def undeclared_events(text, events):
    """The release's shim events a policy does not keep, in release order."""
    _, _, _, _, order = _on_segments(text)
    wanted = set(events)
    return tuple(event for event in order if event not in wanted)


def _narrow_events(text, events):
    """Keep only the declared events in the shim's top-level `on:` mapping."""
    lines, start, end, segments, order = _on_segments(text)
    missing = [event for event in events if event not in segments]
    if missing:
        raise CannotKeep(
            "cannot map declared event(s) "
            + ", ".join(missing)
            + f": not in the release's {SHIM_PATH} on: mapping"
        )
    wanted = set(events)
    kept = [lines[start]]
    for event in order:
        if event in wanted:
            kept.extend(segments[event])
    if end < len(lines) and kept[-1].strip():
        kept.append("\n")
    return "".join(lines[:start] + kept + lines[end:])


def main(argv):
    """Apply one repository's policy to an install checkout."""
    parser = argparse.ArgumentParser(
        description="Apply a manifest's shim-policy declaration after install."
    )
    parser.add_argument("manifest")
    parser.add_argument("repo", help="owner/repo")
    parser.add_argument("checkout", help="the branch fullsend repos install opened")
    args = parser.parse_args(argv)
    # fleet imports this module, so the driver is imported only when this
    # module runs as its own entry point.
    import fleet

    try:
        with open(args.manifest, encoding="utf-8") as handle:
            ref = check_fleet_pin.manifest_ref(handle.read())
        build = fleet.ensure(ref, args.manifest)
        decision, reason = keep_drift(
            args.manifest,
            args.repo,
            args.checkout,
            renderer_dir=build.destination,
        )
    except (
        CannotKeep,
        OSError,
        UnicodeDecodeError,
        ValueError,
        fleet.CannotRun,
    ) as exc:
        print(f"problem: {exc}", file=sys.stderr)
        return 2
    print(f"keep-drift: repo={args.repo} decision={decision} reason={reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
