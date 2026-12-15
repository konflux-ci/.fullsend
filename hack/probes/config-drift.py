#!/usr/bin/env python3
"""Compare each repo's live .fullsend/config.yaml against the manifest render.

A converge PR that was cut before the repo changed its own routing will revert
that change when it merges. This finds those repos: it renders the manifest
entry and compares the routing-relevant keys (roles, agents, tracker) with what
is on the default branch.

    python3 config-drift.py <manifest> [owner/repo ...]

Exit code 0 when every repo matches, 1 when any repo differs.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request

import yaml

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)
import fleet  # noqa: E402

GITHUB = "https://api.github.com"
ROUTING_KEYS = ("roles", "agents", "tracker")


def token() -> str:
    out = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise SystemExit("no GitHub credential in the credential store")


def fetch(repo: str, path: str, ref: str) -> str | None:
    req = urllib.request.Request(
        f"{GITHUB}/repos/{repo}/contents/{path}?ref={ref}",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode()
    except Exception:
        return None


def norm_agents(cfg: dict) -> list[tuple]:
    out = []
    for a in cfg.get("agents") or []:
        out.append(
            (
                a.get("name"),
                (a.get("source") or "").strip(),
                (a.get("runtime") or "").strip(),
                a.get("enabled") is False,
                " ".join((a.get("trigger") or "").split()),
            )
        )
    return out


def duplicate_keys(text: str) -> list[tuple[str, int, int]]:
    """Return (key path, first line, duplicate line) for repeated mapping keys.

    fullsend decodes config.yaml with a strict decoder that rejects a repeated
    key ("mapping key \"agents\" already defined at line 7"). PyYAML's
    safe_load instead keeps the last one silently, so a file like that looks
    fine to every other check while every fullsend run fails to start.
    """
    try:
        node = yaml.compose(text)
    except yaml.YAMLError as exc:  # not YAML at all
        return [("PARSE-ERROR", 0, 0, str(exc).replace("\n", " ")[:160])]  # type: ignore[list-item]
    found: list[tuple[str, int, int]] = []

    def walk(current, path=""):
        if isinstance(current, yaml.MappingNode):
            seen: dict[str, int] = {}
            for key_node, value_node in current.value:
                name = key_node.value if isinstance(key_node, yaml.ScalarNode) else "?"
                line = key_node.start_mark.line + 1
                if name in seen:
                    found.append((path + name, seen[name], line))
                else:
                    seen[name] = line
                walk(value_node, f"{path}{name}.")
        elif isinstance(current, yaml.SequenceNode):
            for index, item in enumerate(current.value):
                walk(item, f"{path}[{index}].")

    if node is not None:
        walk(node)
    return found


def main() -> int:
    global tok
    tok = token()
    manifest = sys.argv[1]
    only = set(sys.argv[2:])

    # Any org, not just konflux-ci: this probe is used for every fleet
    # manifest. Agent entries sit deeper than four spaces, so the anchor keeps
    # them out.
    repos = re.findall(r"^    - name: (\S+/\S+)$", open(manifest).read(), re.M)
    if not repos:
        print(f"no repo entries matched in {manifest} — refusing to report a clean result", file=sys.stderr)
        return 2

    doc = yaml.safe_load(open(manifest)) or {}
    tag = (doc.get("github") or {}).get("fullsend_ref")
    if not tag:
        print(f"{manifest} names no github.fullsend_ref", file=sys.stderr)
        return 2
    try:
        build = fleet.ensure(tag, manifest)
    except fleet.CannotRun as exc:
        print(str(exc), file=sys.stderr)
        return 2

    drift, missing, same, broken = [], [], [], []
    for repo in repos:
        if only and repo not in only:
            continue
        live_raw = fetch(repo, ".fullsend/config.yaml", "main")
        if live_raw is None:
            missing.append(repo)
            continue
        dups = duplicate_keys(live_raw)
        if dups:
            broken.append((repo, dups))
            continue
        live = yaml.safe_load(live_raw) or {}
        rendered_raw = subprocess.run(
            [build.probes, "render", manifest, repo],
            capture_output=True,
            text=True,
        ).stdout
        rendered = yaml.safe_load(rendered_raw) or {}
        diffs = []
        if (live.get("roles") or []) != (rendered.get("roles") or []):
            diffs.append("roles")
        if norm_agents(live) != norm_agents(rendered):
            diffs.append("agents")
        if (live.get("tracker") or {}) != (rendered.get("tracker") or {}):
            diffs.append("tracker")
        if diffs:
            drift.append((repo, diffs))
        else:
            same.append(repo)

    print(f"in sync: {len(same)}")
    if broken:
        print(f"UNPARSEABLE (duplicate keys — every fullsend run fails here): {len(broken)}")
        for repo, dups in broken:
            for entry in dups:
                if len(entry) == 4:  # PARSE-ERROR
                    print(f"   {repo:45s} {entry[3]}")
                else:
                    key, first, dup = entry
                    print(f"   {repo:45s} {key!r} defined at line {first} and again at line {dup}")
    print(f"no config on main (not installed yet): {len(missing)}")
    for r in missing:
        print(f"   {r}")
    print(f"ROUTING DRIFT: {len(drift)}")
    for repo, diffs in drift:
        print(f"   {repo:45s} {','.join(diffs)}")
    return 0 if not drift and not broken else 1


if __name__ == "__main__":
    sys.exit(main())
