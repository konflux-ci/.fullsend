#!/usr/bin/env python3
"""Preview what `fullsend repos install` would change for one repo, locally.

Renders the three installer-owned files from a manifest and diffs them against
the repo's default branch. Nothing is written to the repo.

    preview-change.py <manifest> <owner/repo> [--keep-runner] [--write DIR]

**--keep-runner** substitutes the runner image the repo uses today
(`runner_image:` / `runs-on:`) into the rendered files. That is the option 2
workflow: keep the real upgrade changes, drop the GitHub runner churn that comes
from `config.DefaultGHRunner` being compiled in (fullsend-ai/fullsend#10015).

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


def runner_values(text: str | None) -> set[str]:
    values = set()
    if not text:
        return values
    for line in text.splitlines():
        for pattern in RUNNER_PATTERNS:
            match = pattern.match(line)
            if match:
                values.add(match.group(2))
    return values


def keep_runner(rendered: str, current: str | None, keep: bool) -> str:
    """Re-apply the repo's current runner image(s) to the rendered text."""
    if not keep:
        return rendered
    wanted = runner_values(current)
    if not wanted:
        return rendered
    current_runners = [v for v in wanted if v.startswith("ubuntu-")]
    current_runners = current_runners or sorted(wanted)
    replacement = current_runners[0]
    lines = []
    for line in rendered.splitlines(keepends=True):
        for pattern in RUNNER_PATTERNS:
            match = pattern.match(line.rstrip("\n"))
            if match and match.group(2).startswith("ubuntu-"):
                line = f"{match.group(1)}{replacement}\n"
                break
        lines.append(line)
    return "".join(lines)


def main() -> int:
    global tok
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest")
    parser.add_argument("repo")
    parser.add_argument("--ref", default=None)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--keep-runner", action="store_true")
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
        print(f"{args.repo}: no changes" + (" (runner image preserved)" if args.keep_runner else ""))
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
