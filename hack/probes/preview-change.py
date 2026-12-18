#!/usr/bin/env python3
"""Preview what `fullsend repos install` would change for one repo, locally.

Renders the files the pinned release owns from a manifest and diffs them
against the repo's default branch. Nothing is written to the repo.

The owned files come from `hack/fullsend_ownership.py`, not a list here, so a
release that adds or drops a template changes the preview. The managed Jira
poller is planned from the rendered config: it is rendered while
`tracker.jira.poll.enabled` is true, removed when the file carries the
`# fullsend-component: jira-poll` marker, and left alone otherwise.

The probes come from the pinned toolchain `hack/fleet.py` caches for the
manifest's ref, beside the verified CLI built from that same commit. The
preview refuses to run when the record beside the probes names another commit.

    preview-change.py <manifest> <owner/repo> [--write DIR]

A repository that deliberately differs from the render declares the difference
in the `shim-policy.yaml` beside its manifest, paired with a shim field in
`expected-drift.yaml`; `hack/keep_drift.py` applies it at the fix-up step, and
`hack/fleet.py preview` shows the declared result.

**--write DIR** writes the resulting files into DIR so they can be committed and
pushed as a PR instead of accepting the installer's PR. The files are the raw
render: a repository that declares a difference in `shim-policy.yaml` needs
`hack/fleet.py preview --write` so the declaration is applied. It does not
stage deletions: a managed Jira poller that must be removed is reported, and
the operator removes it in the branch that applies DIR.

Exit status: 0 when the resulting files match the repo, 1 when they differ.
"""
import argparse
import difflib
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

import yaml

PROBES = os.path.dirname(os.path.abspath(__file__))
PROBE_BINARY = None
SUBCOMMANDS = {
    "renderprobe": "render",
    "shimprobe": "shim",
    "scaffoldprobe": "scaffold",
    "templateprobe": "template",
    "pollprobe": "poll",
}
sys.path.insert(0, os.path.dirname(PROBES))
import fleet  # noqa: E402
import fullsend_ownership  # noqa: E402

CONFIG_PATH = fullsend_ownership.CONFIG_PATH
SHIM_PATH = fullsend_ownership.TEMPLATE_DESTINATIONS["templates/shim-per-repo.yaml"]
FORK_TEMPLATE = "templates/fork-pr-per-repo.yaml"
FORK_PATH = fullsend_ownership.TEMPLATE_DESTINATIONS[FORK_TEMPLATE]
JIRA_CREDENTIAL_SECRETS = {
    "FULLSEND_JIRA_TOKEN",
    "FULLSEND_JIRA_EMAIL",
    "FULLSEND_JIRA_CLIENT_ID",
    "FULLSEND_JIRA_CLIENT_SECRET",
}
RENDER = "render"
REMOVE = "remove"
LEAVE_ALONE = "leave alone"
POLLER_PATH = fullsend_ownership.POLLER_PATH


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
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SystemExit(f"reading {repo}/{path}: HTTP {exc.code}") from None
    except Exception as exc:
        raise SystemExit(f"reading {repo}/{path}: {exc}") from None


def probe_command(name: str, args: list[str]) -> list[str]:
    """The command for a probe in the pinned toolchain."""
    if PROBE_BINARY is None:
        raise SystemExit("the pinned toolchain carries no verified probes")
    return [PROBE_BINARY, SUBCOMMANDS[name], *args]


def built_revision() -> str | None:
    """The release commit recorded beside the probe binary, if any."""
    if PROBE_BINARY is None:
        return None
    path = os.path.join(os.path.dirname(PROBE_BINARY), "fullsend-source-revision")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip() or None
    except FileNotFoundError:
        return None


def resolve_ref(ref: str) -> str:
    """The full commit SHA a ref names in the source checkout."""
    if re.fullmatch(r"[0-9a-fA-F]{40}", ref):
        return ref.lower()
    src = os.path.expanduser(
        os.environ.get("FULLSEND_SRC", fullsend_ownership.DEFAULT_FULLSEND_SRC)
    )
    out = subprocess.run(
        ["git", "-C", src, "rev-parse", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise SystemExit(f"cannot resolve {ref!r} in {src}: {out.stderr.strip()}")
    return out.stdout.strip().lower()


def require_probe_revision(ref: str) -> None:
    """Refuse to preview with probes built from a different release."""
    built = built_revision()
    if built is None:
        raise SystemExit(f"the probes record no release revision for {ref}")
    wanted = resolve_ref(ref)
    if built.lower() != wanted:
        raise SystemExit(f"the probes record {built}, not {wanted}")


def failure_message(cmd: list[str], out: subprocess.CompletedProcess) -> str:
    """What a failed probe invocation records: its whole stderr.

    The probe names the file and the cause, and it names them last, after the
    command and usage lines, so any fixed prefix keeps only a symptom. A
    shorter note, if one is ever wanted, belongs where the note is printed:
    the record is the whole stderr.
    """
    return f"{cmd[0]} failed: {out.stderr.strip()}"


def run(cmd: list[str]) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(failure_message(cmd, out))
    return out.stdout


def probe(
    kind: str, manifest: str, repo: str, ref: str, tag: str, path: str | None = None
) -> str:
    if kind == "render":
        return run(probe_command("renderprobe", [manifest, repo]))
    if kind == "shim":
        return run(probe_command("shimprobe", [ref, tag]))
    if kind == "scaffold":
        if path is None:
            raise SystemExit("scaffold probe needs a path")
        return run(probe_command("scaffoldprobe", [path, ref, tag]))
    raise SystemExit(f"unknown probe {kind}")


def poller_inputs(current: str | None) -> tuple[bool, bool, list[str]]:
    """The caller's variable inputs, as the current managed caller shows them.

    The release chooses the poll caller's secret lines from repository secrets
    the preview cannot read; the current managed caller is the best evidence.
    An absent or unmanaged caller defaults to the token install MIGRATION.md
    documents: no account email, no OAuth, no authorization variables.
    """
    if not current or not fullsend_ownership.is_owned(POLLER_PATH, current):
        return False, False, []
    try:
        doc = yaml.safe_load(current) or {}
    except yaml.YAMLError:
        return False, False, []
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    job = jobs.get("poll") if isinstance(jobs, dict) else None
    secrets = job.get("secrets") if isinstance(job, dict) else None
    names = (
        {name for name in secrets if isinstance(name, str)}
        if isinstance(secrets, dict)
        else set()
    )
    email = "FULLSEND_JIRA_EMAIL" in names
    oauth = {"FULLSEND_JIRA_CLIENT_ID", "FULLSEND_JIRA_CLIENT_SECRET"} <= names
    authorization = sorted(
        name
        for name in names
        if name.startswith("FULLSEND_JIRA_") and name not in JIRA_CREDENTIAL_SECRETS
    )
    return email, oauth, authorization


def render_file(
    path: str,
    rendered_config: str,
    current: str | None,
    manifest: str,
    repo: str,
    ref: str,
    tag: str,
) -> str:
    """The release's bytes for one managed path."""
    if path == CONFIG_PATH:
        text = rendered_config
        if current:
            marker = "\n".join(current.splitlines()[:2]) + "\n"
            text = marker + text
    elif path == SHIM_PATH:
        text = probe("shim", manifest, repo, ref, tag)
    elif path == FORK_PATH:
        text = run(
            probe_command("templateprobe", [path, FORK_TEMPLATE, ref, tag])
        )
    elif path == POLLER_PATH:
        email, oauth, authorization = poller_inputs(current)
        text = run(
            probe_command(
                "pollprobe",
                [
                    ref,
                    tag,
                    "1" if email else "0",
                    "1" if oauth else "0",
                    *authorization,
                ],
            )
        )
    elif path.startswith(fullsend_ownership.WORKFLOW_DIR):
        text = probe("scaffold", manifest, repo, ref, tag, path)
    else:
        raise SystemExit(f"no renderer for managed path {path}")
    return text


def poll_enabled(rendered_config: str) -> bool:
    """Whether the rendered config installs the managed Jira poller."""
    doc = yaml.safe_load(rendered_config) or {}
    tracker = doc.get("tracker") if isinstance(doc, dict) else None
    if not isinstance(tracker, dict) or list(tracker) != ["jira"]:
        return False
    jira = tracker.get("jira")
    poll = jira.get("poll") if isinstance(jira, dict) else None
    return isinstance(poll, dict) and poll.get("enabled") is True


def plan(managed, rendered_config: str, present: dict) -> list[tuple[str, str]]:
    """What the preview must do for each managed path.

    `managed` is the pinned release's path list, `rendered_config` its
    rendered `.fullsend/config.yaml`, and `present` the current text at each
    path (None when the file does not exist).
    """
    enabled = poll_enabled(rendered_config)
    actions = []
    for path in managed:
        if path != POLLER_PATH:
            actions.append((path, RENDER))
            continue
        current = present.get(path)
        if current is not None and not fullsend_ownership.is_owned(path, current):
            actions.append((path, LEAVE_ALONE))
        elif enabled:
            actions.append((path, RENDER))
        elif current is not None:
            actions.append((path, REMOVE))
    return actions


def main() -> int:
    global tok, PROBE_BINARY
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest")
    parser.add_argument("repo")
    parser.add_argument("--ref", default=None)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--write", default=None)
    args = parser.parse_args()

    tok = token()
    doc = yaml.safe_load(open(args.manifest)) or {}
    tag = args.tag or (doc.get("github") or {}).get("fullsend_ref")
    if not tag:
        raise SystemExit(f"{args.manifest} names no github.fullsend_ref")
    try:
        build = fleet.ensure(tag, args.manifest)
    except fleet.CannotRun as exc:
        raise SystemExit(str(exc)) from None
    PROBE_BINARY = build.probes
    ref = build.revision
    if args.ref:
        ref = resolve_ref(args.ref)
        require_probe_revision(ref)
    try:
        managed = fullsend_ownership.managed_paths(ref)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    rendered_config = probe("render", args.manifest, args.repo, ref, tag)
    present = {path: fetch(args.repo, path, "main") for path in managed}

    changed = False
    for path, action in plan(managed, rendered_config, present):
        current = present.get(path)
        if action == LEAVE_ALONE:
            print(
                f"{args.repo}: {path} exists but is not managed by fullsend; "
                "left it alone"
            )
            continue
        if action == REMOVE:
            desired = ""
        else:
            desired = render_file(
                path, rendered_config, current, args.manifest, args.repo, ref, tag
            )
        if args.write and action == REMOVE:
            print(
                f"{args.repo}: --write does not stage deletions; "
                f"remove {path} in the branch that applies DIR"
            )
        elif args.write:
            target = os.path.join(args.write, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w") as fh:
                fh.write(desired)
        if current == desired:
            continue
        changed = True
        print(f"== {path}")
        label = "would-be-removed" if action == REMOVE else "would-be-installed"
        diff = difflib.unified_diff(
            (current or "").splitlines(), desired.splitlines(),
            f"{args.repo}:main", label, lineterm="",
        )
        for line in diff:
            print(line)
        print()
    if not changed:
        print(f"{args.repo}: no changes")
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
