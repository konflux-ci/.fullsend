#!/usr/bin/env python3
"""Preview what `fullsend repos install` would change for one repo, locally.

Renders the three installer-owned files from a manifest and diffs them against
the repo's default branch. Nothing is written to the repo.

    preview-change.py <manifest> <owner/repo> [--keep-runner] [--keep-events]
                      [--write DIR]

**--keep-runner** substitutes the runner image the repo uses today
(`runner_image:` / `runs-on:`) into the rendered files. That is the option 2
workflow: keep the real upgrade changes, drop the GitHub runner churn that comes
from `config.DefaultGHRunner` being compiled in (fullsend-ai/fullsend#10015).

**--keep-events** splices the repo's current `on:` block back into the rendered
shim, so a repo that deliberately narrowed its workflow events keeps its
subscription. The shim template always subscribes to issues, issue_comment,
pull_request and pull_request_review, and no manifest field selects them yet.
A repo using this is NOT converged: its bytes differ from the render, so
`repos status` reports drift and `status-gate` stays red until the template
learns to follow the config's triggers.

**--write DIR** writes the resulting files into DIR so they can be committed and
pushed as a PR instead of accepting the installer's PR.

Exit status: 0 when the resulting files match the repo, 1 when they differ.
"""
import argparse
import difflib
import os
import re
import subprocess
import sys
import urllib.request

PROBES = os.path.dirname(os.path.abspath(__file__))
FILES = [
    (".fullsend/config.yaml", "render"),
    (".github/workflows/fullsend.yaml", "shim"),
    (".github/workflows/prioritize.yml", "scaffold"),
]
RUNNER_PATTERNS = (re.compile(r"^(\s*runner_image:\s*)(\S+)\s*$"), re.compile(r"^(\s*runs-on:\s*)(\S+)\s*$"))
TOP_LEVEL = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*:")


def token() -> str:
    out = subprocess.run(
        ["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
        capture_output=True, text=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise SystemExit("no GitHub credential in the credential store")


def fetch(repo: str, path: str, ref: str) -> str | None:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode()
    except Exception:
        return None


def probe_bin(name: str) -> str:
    """Wrappers are written to /tmp/bin by build.sh; fall back to this directory."""
    local = os.path.join(PROBES, name)
    return local if os.path.exists(local) else os.path.join("/tmp/bin", name)


def probe(kind: str, manifest: str, repo: str, ref: str, tag: str) -> str:
    if kind == "render":
        cmd = [probe_bin("renderprobe"), manifest, repo]
    elif kind == "shim":
        cmd = [probe_bin("shimprobe"), ref, tag]
    else:
        cmd = [probe_bin("scaffoldprobe"), ".github/workflows/prioritize.yml", ref, tag]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"{cmd[0]} failed: {out.stderr.strip()[:200]}")
    return out.stdout


def runner_values(text: str | None, pattern: re.Pattern[str]) -> list[str]:
    """The runner images a file sets for one key, in file order.

    Per key, not per file: a repo can run `runner_image: ubuntu-24.04` for the
    agent job and `runs-on: ubuntu-26.04` for a companion job, and keeping one
    value for both would silently move one of them.
    """
    values = []
    if not text:
        return values
    for line in text.splitlines():
        match = pattern.match(line)
        if match and match.group(2).startswith("ubuntu-"):
            values.append(match.group(2))
    return values


def keep_runner(rendered: str, current: str | None, keep: bool) -> str:
    """Re-apply the repo's current runner image(s) to the rendered text."""
    if not keep:
        return rendered
    wanted = [runner_values(current, pattern) for pattern in RUNNER_PATTERNS]
    if not any(wanted):
        return rendered
    seen = [0] * len(RUNNER_PATTERNS)
    lines = []
    for line in rendered.splitlines(keepends=True):
        for index, pattern in enumerate(RUNNER_PATTERNS):
            match = pattern.match(line.rstrip("\n"))
            if not match or not match.group(2).startswith("ubuntu-"):
                continue
            values = wanted[index]
            if values:
                line = f"{match.group(1)}{values[min(seen[index], len(values) - 1)]}\n"
            seen[index] += 1
            break
        lines.append(line)
    return "".join(lines)


def on_block(text: str) -> tuple[int, int] | None:
    """Line range of the top-level `on:` block in a workflow, or None."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.startswith("on:")), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and not TOP_LEVEL.match(lines[end]):
        end += 1
    return start, end


def keep_events(rendered: str, current: str | None, keep: bool) -> str:
    """Re-apply the repo's current workflow `on:` block to the rendered shim."""
    if not keep or not current:
        return rendered
    wanted, have = on_block(current), on_block(rendered)
    if not wanted or not have:
        return rendered
    cur, ren = current.splitlines(keepends=True), rendered.splitlines(keepends=True)
    return "".join(ren[: have[0]] + cur[wanted[0]: wanted[1]] + ren[have[1]:])


def main() -> int:
    global tok
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest")
    parser.add_argument("repo")
    parser.add_argument("--ref", default=None)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--keep-runner", action="store_true")
    parser.add_argument("--keep-events", action="store_true")
    parser.add_argument("--write", default=None)
    args = parser.parse_args()

    tok = token()
    ref, tag = args.ref, args.tag
    if not ref or not tag:
        import yaml
        doc = yaml.safe_load(open(args.manifest)) or {}
        tag = tag or (doc.get("github") or {}).get("fullsend_ref")
        ref = ref or subprocess.run(
            ["git", "ls-remote", "https://github.com/fullsend-ai/fullsend", f"refs/tags/{tag}^{{}}"],
            capture_output=True, text=True,
        ).stdout.split()[0]

    changed = False
    for path, kind in FILES:
        current = fetch(args.repo, path, "main")
        rendered = probe(kind, args.manifest, args.repo, ref, tag)
        if kind == "render" and current:
            marker = "\n".join(current.splitlines()[:2]) + "\n"
            rendered = marker + rendered
        desired = keep_runner(rendered, current, args.keep_runner)
        if kind == "shim":
            desired = keep_events(desired, current, args.keep_events)
        if args.write:
            os.makedirs(os.path.join(args.write, os.path.dirname(path)), exist_ok=True)
            with open(os.path.join(args.write, path), "w") as fh:
                fh.write(desired)
        if current == desired:
            continue
        changed = True
        print(f"== {path}")
        diff = difflib.unified_diff(
            (current or "").splitlines(), desired.splitlines(),
            f"{args.repo}:main", "would-be-installed", lineterm="",
        )
        for line in diff:
            print(line)
        print()
    if not changed:
        kept = [n for n, on in (("runner image preserved", args.keep_runner),
                                ("workflow events preserved", args.keep_events)) if on]
        print(f"{args.repo}: no changes" + (f" ({', '.join(kept)})" if kept else ""))
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
