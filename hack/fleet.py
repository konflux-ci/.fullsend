#!/usr/bin/env python3
"""The local operator loop for one fullsend manifest, on the operator's token.

Every verdict about a manifest comes from the tool in `hack/` that CI also
runs: `check_fleet_pin.py`, `check-manifest-overlap.sh`,
`check_expected_drift.py`, `validate-manifest`, `check_status.py`,
`plan_apply.py` and `drift_report.py`. The driver resolves the inputs those
tools need (the selected ref's commit, the agents SHA, the sandbox image),
sequences them, and enforces its own guardrails: the ref, the private
toolchain cache, and the dirty manifest. The `judge_*` functions take
already-read inputs and return a verdict and an exit status without doing
I/O; the `cmd_*` functions do the reading, git and subprocess work and print.

It does not replace the pull-request gate or the nightly report. Nothing here
blocks a merge and nothing here runs on a schedule.

Identity is advisory. `GET /user` is unavailable to installation tokens, so
`authenticate()` prints the login when it can and otherwise carries on with
the token; only the token's presence is required.

usage:
  fleet.py validate [MANIFEST ...]
  fleet.py status MANIFEST [--payload FILE] [--write DIR]
  fleet.py plan BASE HEAD
  fleet.py apply MANIFEST
  fleet.py drift MANIFEST [--issues FILE] [--run-url URL]
  fleet.py pins MANIFEST OWNER/REPO CHECKOUT
  fleet.py converge MANIFEST OWNER/REPO CHECKOUT [--dry-run]
  fleet.py bump-review FROM TO
  fleet.py fixup MANIFEST OWNER/REPO CHECKOUT
  fleet.py preview MANIFEST OWNER/REPO [--write DIR]
  fleet.py review BASE HEAD [--format md|json]
  fleet.py review-comment --status DIR --base BASE --head HEAD --head-sha SHA [--health FILE] [--health-exit N]
  fleet.py health MANIFEST [OWNER/REPO ...]

Exit status: 0 pass or nothing to do, 1 fail, changed or refused,
2 could not check.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import fcntl
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple

import yaml

HACK = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HACK)
sys.path.insert(0, HACK)

import check_expected_drift  # noqa: E402
import check_fleet_pin  # noqa: E402
import check_shim_policy  # noqa: E402
import check_status  # noqa: E402
import drift_report  # noqa: E402
import fullsend_ownership  # noqa: E402
import keep_drift  # noqa: E402
import plan_apply  # noqa: E402
import review  # noqa: E402

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CANNOT_CHECK = 2


def _default_build_root():
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(cache, "fullsend-fleet")


BUILD_ROOT = _default_build_root()
REWRITER = os.path.join(HACK, "rewrite_pins.py")
HEALTH_HARNESS = ".fullsend/harness"
# One Contents listing returns at most 1000 entries; a full page may be cut.
HEALTH_LISTING_LIMIT = 1000
HEALTH_HARNESS_SUFFIXES = (".yaml", ".yml")
HEALTH_WORKFLOWS = ".github/workflows"
AGENTS_REMOTE = "https://github.com/fullsend-ai/agents.git"
SANDBOX_IMAGE_RE = re.compile(
    r"ghcr\.io/fullsend-ai/fullsend-sandbox@sha256:[0-9a-f]{64}"
)


class Verdict(NamedTuple):
    """A verdict to print and the exit status that goes with it."""

    text: str
    exit_status: int


class CannotRun(Exception):
    """A local condition the wrapper cannot judge; always exit 2, never a pass."""


class IdentityUnreadable(Exception):
    """`GET /user` did not reveal the token's owner; identity is advisory."""


class Identity(NamedTuple):
    """The best-effort owner of a token, or the note that replaces it.

    Exactly one of `login` and `note` is set.
    """

    login: str | None
    note: str | None = None


class Decision(NamedTuple):
    """The kept-drift outcome for one repository."""

    decision: str
    reason: str


DECISION_CLOSE = "close"
DECISION_OPEN = "leave-open"


class Preview(NamedTuple):
    """What one preview rendered, decided, and would write.

    `checked` is False when the preview never reached a verdict because the
    toolchain or the clone was unavailable; that is a gap, not a finding.
    """

    ok: bool
    parsed: bool
    decision: str
    diff: str
    error: str
    files: dict
    notes: tuple
    removals: tuple = ()
    checked: bool = True


class Side(NamedTuple):
    """One revision's materialized manifests and the pin they agree on."""

    paths: dict
    pin: str


class Build(NamedTuple):
    """One ref's cached toolchain: its programs, commit, and checkout."""

    destination: str
    revision: str
    source: str
    fullsend: str
    validator: str
    renderer: str
    facts: str


class ToolchainError(CannotRun):
    """A toolchain step failed; nothing was published to the cache."""


class ToolMissing(ToolchainError):
    """A program a command needs is not on PATH."""


class AssetMissing(ToolchainError):
    """The release does not carry an asset the toolchain needs."""


class SignatureInvalid(ToolchainError):
    """The release's checksums do not verify against their signature."""


class ChecksumMismatch(ToolchainError):
    """The release archive does not match the signed checksums."""


class CertificateIdentityMismatch(ToolchainError):
    """The signature was made by something other than the release workflow."""


class RendererBuildFailed(ToolchainError):
    """A local program would not compile against the release checkout."""


class NetworkFailure(ToolchainError):
    """The release could not be downloaded."""


def _clean(problems):
    lines = [f"problem: {problem}" for problem in problems]
    lines.append("verdict: " + ("fail" if problems else "pass"))
    return Verdict("\n".join(lines), EXIT_FAIL if problems else EXIT_PASS)


def judge_validate(manifests, expected_drifts=None, cli_checks=(), policies=None):
    """Combine pin agreement, expected-drift, shim-policy and validator checks.

    `manifests` maps a label to its text; agreement is a rule over all of them.
    `expected_drifts` and `policies` map the labels to check to the text of the
    `expected-drift.yaml` and `shim-policy.yaml` beside them, absent when there
    is no such file. `cli_checks` is `(label, exit_status, output)` for the
    checks that are only a command line (overlap, validate-manifest).
    """
    problems = []
    try:
        problems += [
            f"pin-agreement: {problem}"
            for problem in check_fleet_pin.check_agreement(manifests)
        ]
        for label, text in manifests.items():
            expected = (expected_drifts or {}).get(label)
            if expected is not None:
                problems += [
                    f"expected-drift: {label}: {problem}"
                    for problem in check_expected_drift.check(expected, text)
                ]
            policy = (policies or {}).get(label)
            problems += [
                f"shim-policy: {label}: {problem}"
                for problem in check_shim_policy.check(text, policy, expected)
            ]
    except check_status.CannotCheck as exc:
        return Verdict(f"problem: {exc}\nverdict: cannot check", EXIT_CANNOT_CHECK)
    for label, status, output in cli_checks:
        if status != EXIT_PASS:
            problems.append(f"{label}: exit {status}: {output.strip()}")
    return _clean(problems)


def judge_status(head_text, base_text, payload_text, expected_drift=None):
    """One manifest change judged against `repos status --json`, as drift.

    The layout is this function's own; the verdict and every table row come
    from `check_status.classify`, including the declarations passed through.
    """
    try:
        report = check_status.classify(
            head_text, base_text, payload_text, expected_drift
        )
    except check_status.CannotCheck as exc:
        return Verdict(f"problem: {exc}\nverdict: cannot check", EXIT_CANNOT_CHECK)
    lines = [f"{'repo':<44} {'state':<14} drift"]
    lines += [
        f"{name:<44} {state:<14} {drift}" for name, state, drift in report.table
    ]
    lines += report.notes
    lines += report.problems
    lines.append(f"verdict: {report.verdict}")
    return Verdict("\n".join(lines), report.exit_status)


def judge_plan(base_docs, head_docs):
    """Which repositories a branch would touch, from the two parsed revisions."""
    try:
        plan = plan_apply.build_plan(base_docs, head_docs)
    except plan_apply.CannotPlan as exc:
        text = f"problem: {exc}\nverdict: cannot plan"
        return Verdict(text, plan_apply.EXIT_CANNOT_PLAN)
    return Verdict(json.dumps(plan, indent=2), plan_apply.EXIT_PLANNED)


def judge_drift(manifest_text, payload_text, run_url, issues, expected_drift=None):
    """What the nightly report would open, update, reopen or close."""
    try:
        records = drift_report.build_report(
            manifest_text, payload_text, run_url, issues, expected_drift
        )
    except drift_report.CannotCheck as exc:
        text = f"problem: {exc}\nverdict: cannot check"
        return Verdict(text, drift_report.EXIT_CANNOT_CHECK)
    return Verdict(
        json.dumps({"records": records}, indent=2), drift_report.EXIT_DECIDED
    )


def judge_apply(dirty):
    """Refuse install while the manifest has uncommitted changes."""
    if dirty:
        return Verdict(
            "refusing: the manifest is dirty; commit or stash it first, because "
            "install rewrites the file it is given",
            EXIT_FAIL,
        )
    return Verdict("manifest is clean", EXIT_PASS)


def install_commands(fullsend, manifest, repo=None):
    """The dry run and the install. Neither ever carries `--direct`."""
    target = [repo] if repo else []
    dry_run = [
        fullsend,
        "repos",
        "install",
        "--dry-run",
        *target,
        "-f",
        manifest,
    ]
    install = [fullsend, "repos", "install", *target, "-f", manifest]
    return dry_run, install


def all_manifests():
    """Every manifest the pull-request gate checks in this repository."""
    return sorted(
        glob.glob(os.path.join(ROOT, "manifests", "*", "repos.yaml"))
        + glob.glob(os.path.join(ROOT, "manifests", "*", "*", "repos.yaml"))
    )


def read_text(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotRun(f"cannot read {path}: {exc}") from exc


find_tool = shutil.which
RELEASE_BASE = "https://github.com/fullsend-ai/fullsend/releases/download"
RELEASE_ISSUER = "https://token.actions.githubusercontent.com"
RELEASE_IDENTITY = (
    "https://github.com/fullsend-ai/fullsend/.github/workflows/"
    "release.yml@refs/tags/{ref}"
)
TOOLCHAIN_TOOLS = ("go", "cosign")
PROGRAMS = ("fullsend", "validate-manifest", "config-renderer", "release-facts")
RELEASE_TAG_RE = re.compile(
    r"^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z][0-9A-Za-z.-]*)?$"
)


def run_command(command, **kwargs):
    try:
        return subprocess.run(command, capture_output=True, text=True, **kwargs)
    except FileNotFoundError as exc:
        raise ToolMissing(
            f"{command[0]} is not on PATH; install it (see "
            "skills/fullsend-fleet/SKILL.md)"
        ) from exc


def git(run, *args):
    return run(["git", "-C", ROOT, *args])


def architecture():
    """The release asset's architecture name for this machine."""
    machine = platform.machine().lower()
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)


def build_inputs_digest(root=None):
    """A digest of the local sources the pinned build compiles."""
    root = HACK if root is None else root
    digest = hashlib.sha256()
    inputs = [
        os.path.join(root, "build-fullsend.sh"),
        os.path.join(root, "manifest-validator"),
        os.path.join(root, "config-renderer"),
        os.path.join(root, "release-facts"),
        os.path.join(root, "fleetmanifest"),
    ]
    try:
        for path in inputs:
            if os.path.isfile(path):
                files = [path]
            else:
                files = []
                for dirpath, dirnames, filenames in os.walk(path):
                    dirnames[:] = sorted(
                        name for name in dirnames if name != "__pycache__"
                    )
                    for name in sorted(filenames):
                        if name.endswith(".pyc"):
                            continue
                        files.append(os.path.join(dirpath, name))
            for file in files:
                digest.update(os.path.relpath(file, root).encode() + b"\0")
                with open(file, "rb") as handle:
                    digest.update(handle.read())
                digest.update(b"\0")
    except OSError as exc:
        raise CannotRun(f"cannot read the build inputs: {exc}") from exc
    return digest.hexdigest()[:16]


def cache_key(ref):
    """One ref, one architecture, one digest of the local build sources."""
    return f"{ref}-{architecture()}-{build_inputs_digest()}"


def _require_private(path, directory):
    if os.path.islink(path):
        raise CannotRun(f"refusing {path}: it is a symlink")
    info = os.stat(path)
    if info.st_uid != os.getuid():
        raise CannotRun(f"refusing {path}: it is not owned by this user")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise CannotRun(f"refusing {path}: it is not a directory")
    if directory and info.st_mode & 0o077:
        raise CannotRun(f"refusing {path}: it is not private to this user")
    if not directory and not stat.S_ISREG(info.st_mode):
        raise CannotRun(f"refusing {path}: it is not a regular file")
    if not directory and info.st_mode & 0o022:
        raise CannotRun(f"refusing {path}: it is writable by other users")


def private_directory(path):
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        _require_private(path, directory=True)
    except OSError as exc:
        raise CannotRun(f"cannot prepare {path}: {exc}") from exc


def export_fullsend_src(source):
    """Point this process and later workflow steps at the pinned checkout."""
    os.environ["FULLSEND_SRC"] = source
    github_env = os.environ.get("GITHUB_ENV")
    if not github_env:
        return
    try:
        with open(github_env, "a", encoding="utf-8") as handle:
            handle.write(f"FULLSEND_SRC={source}\n")
    except OSError as exc:
        raise CannotRun(f"cannot export FULLSEND_SRC to {github_env}: {exc}") from exc


def export_github_output(values):
    """Publish step outputs when the driver runs as a workflow step."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            for name, value in values.items():
                handle.write(f"{name}={value}\n")
    except OSError as exc:
        raise CannotRun(f"cannot write {path}: {exc}") from exc


def require_release_ref(ref):
    """The cache path and every URL below are built from this string."""
    if not isinstance(ref, str) or not RELEASE_TAG_RE.match(ref):
        raise ToolchainError(
            f"{ref!r} is not a release tag (expected vX.Y.Z)"
        )


def require_platform():
    """The release ships Linux binaries; a macOS CLI would not run."""
    if platform.system() != "Linux":
        raise ToolchainError(
            f"the pinned toolchain uses the release's Linux CLI; "
            f"{platform.system()} hosts are not supported"
        )


def release_assets(ref):
    """The archive, its checksums, and the checksums' signature bundle."""
    version = ref[1:] if ref.startswith("v") else ref
    return (
        f"fullsend_{version}_linux_{architecture()}.tar.gz",
        "checksums.txt",
        "checksums.txt.sigstore.json",
    )


def cosign_program():
    """The verifier's command: $COSIGN when set, else cosign on PATH.

    CI installs cosign with sigstore/cosign-installer and leaves it on PATH.
    A host that already has a released binary outside PATH sets COSIGN instead
    of editing PATH; it is still the verifier that checks the release, and it
    is checked for before anything is downloaded.
    """
    return os.environ.get("COSIGN") or "cosign"


def require_tools(names=TOOLCHAIN_TOOLS):
    for name in names:
        if name == "cosign" and os.environ.get("COSIGN"):
            program = cosign_program()
            if os.sep in program:
                found = os.path.isfile(program) and os.access(program, os.X_OK)
            else:
                found = find_tool(program)
            if not found:
                raise ToolMissing(
                    f"COSIGN={program} is not an executable file; point it at "
                    "a cosign binary, or unset it to use cosign on PATH (see "
                    "skills/fullsend-fleet/SKILL.md)"
                )
            continue
        if not find_tool(name):
            raise ToolMissing(
                f"{name} is required for the pinned toolchain but is not on "
                "PATH; install it (see skills/fullsend-fleet/SKILL.md)"
            )


def _detail(result):
    """The tail of a failed command's output, for the message."""
    return (result.stderr or result.stdout or "").strip()[-400:]


def _download(run, ref, asset, destination):
    url = f"{RELEASE_BASE}/{ref}/{asset}"
    result = run(["curl", "-sS", "-fL", "-o", destination, url])
    if result.returncode == EXIT_PASS:
        return
    detail = _detail(result)
    if "404" in detail:
        raise AssetMissing(f"release asset missing for {ref}: {asset}")
    raise NetworkFailure(f"network failure downloading {url}: {detail}")


def _verify_checksums(run, ref, revision, staging):
    """The checksums must be signed for this ref at this exact commit.

    The identity names the tag, which a moved tag would still satisfy; the
    workflow SHA in the certificate names the commit the release was built
    from, so tying it to the commit we check out pairs one commit's assets
    with one commit's sources.
    """
    checksums = os.path.join(staging, "checksums.txt")
    result = run(
        [
            cosign_program(),
            "verify-blob",
            checksums,
            "--bundle",
            os.path.join(staging, "checksums.txt.sigstore.json"),
            "--certificate-oidc-issuer",
            RELEASE_ISSUER,
            "--certificate-identity",
            RELEASE_IDENTITY.format(ref=ref),
            "--certificate-github-workflow-sha",
            revision,
        ]
    )
    if result.returncode == EXIT_PASS:
        return
    detail = _detail(result)
    lowered = detail.lower()
    if (
        "identities matched" in lowered
        or "certificate identity" in lowered
        or "certificateidentity" in lowered
        or "githubworkflowsha" in lowered
    ):
        raise CertificateIdentityMismatch(
            f"the {ref} checksums certificate identity is not the release "
            f"workflow: {detail}"
        )
    if any(
        marker in lowered
        for marker in (
            "no such host",
            "connection refused",
            "network is unreachable",
            "timeout",
            "tls handshake",
            "unable to fetch",
        )
    ):
        raise NetworkFailure(
            f"network failure verifying the {ref} release: {detail}"
        )
    raise SignatureInvalid(f"the {ref} checksums signature is invalid: {detail}")


def _checksum_line(checksums, archive):
    for line in read_text(checksums).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == archive:
            return line
    return None


def _unpack(run, ref, staging, archive):
    """Match the archive to the signed checksums, then extract the CLI."""
    line = _checksum_line(os.path.join(staging, "checksums.txt"), archive)
    if line is None:
        raise ChecksumMismatch(
            f"the signed {ref} checksums do not name {archive}"
        )
    filtered = os.path.join(staging, archive + ".sha256")
    with open(filtered, "w", encoding="utf-8") as handle:
        handle.write(line + "\n")
    result = run(["sha256sum", "-c", archive + ".sha256"], cwd=staging)
    if result.returncode != EXIT_PASS:
        raise ChecksumMismatch(
            f"{archive} does not match the signed {ref} checksums: "
            + _detail(result)
        )
    result = run(
        ["tar", "-xzf", os.path.join(staging, archive), "-C", staging, "fullsend"]
    )
    if result.returncode != EXIT_PASS:
        raise ToolchainError(
            f"cannot extract {archive} for {ref}: " + _detail(result)
        )
    os.chmod(os.path.join(staging, "fullsend"), 0o755)


def _build_programs(run, staging, source, revision):
    """Build the renderer and the release facts, and the loader they import.

    The source and the commit they built from are recorded so
    `require_renderer_pair` can prove the renderer is the CLI's release.
    """
    checkout = run(["git", "-C", source, "rev-parse", "HEAD"])
    head = checkout.stdout.strip()
    if checkout.returncode != EXIT_PASS or not head:
        raise RendererBuildFailed(
            "cannot read the release checkout's commit: " + _detail(checkout)
        )
    if head != revision:
        raise RendererBuildFailed(
            f"the release checkout is {head}, not the release's {revision}"
        )
    with open(
        os.path.join(staging, "config-renderer-source-revision"),
        "w",
        encoding="utf-8",
    ) as handle:
        handle.write(head + "\n")
    shutil.copytree(
        os.path.join(HACK, "fleetmanifest"),
        os.path.join(source, "cmd", "fleetmanifest"),
        dirs_exist_ok=True,
    )
    for name in ("config-renderer", "release-facts"):
        target = os.path.join(source, "cmd", name)
        os.makedirs(target, exist_ok=True)
        shutil.copyfile(
            os.path.join(HACK, name, "main.go"),
            os.path.join(target, "main.go"),
        )
        result = run(
            [
                "go",
                "build",
                "-o",
                os.path.join(staging, name),
                "./cmd/" + name,
            ],
            cwd=source,
        )
        if result.returncode != EXIT_PASS:
            raise RendererBuildFailed(
                f"the {name} would not build from {revision}: "
                + _detail(result)
            )


def require_renderer_pair(destination):
    """The renderer's own record must name the revision the CLI came from."""
    if not os.path.isfile(os.path.join(destination, "config-renderer")):
        raise ToolchainError(f"the toolchain at {destination} has no renderer")
    cli = read_text(
        os.path.join(destination, "fullsend-source-revision")
    ).strip()
    renderer = read_text(
        os.path.join(destination, "config-renderer-source-revision")
    ).strip()
    if not cli or not renderer:
        raise ToolchainError(f"the toolchain at {destination} records no revision")
    if renderer != cli:
        raise ToolchainError(
            f"the renderer at {destination} records {renderer!r}, not the CLI's "
            f"{cli!r}"
        )
    return cli


def _toolchain_complete(destination):
    source = os.path.join(destination, "source")
    if not os.path.isdir(source):
        return False
    if not all(
        os.path.isfile(os.path.join(destination, name))
        and os.access(os.path.join(destination, name), os.X_OK)
        for name in PROGRAMS
    ):
        return False
    try:
        require_renderer_pair(destination)
    except (CannotRun, OSError):
        return False
    return True


def _open_toolchain(destination, out=print):
    source = os.path.join(destination, "source")
    paths = {}
    for name in PROGRAMS:
        path = os.path.join(destination, name)
        _require_private(path, directory=False)
        paths[name] = path
    _require_private(source, directory=True)
    revision = require_renderer_pair(destination)
    export_fullsend_src(source)
    out(f"toolchain from {revision}")
    out(f"pinned checkout: {source}")
    return Build(
        destination,
        revision,
        source,
        paths["fullsend"],
        paths["validate-manifest"],
        paths["config-renderer"],
        paths["release-facts"],
    )


@contextlib.contextmanager
def _publish_lock(key):
    """One publisher per cache key; a second waiter rechecks and reuses."""
    path = os.path.join(BUILD_ROOT, f".{key}.lock")
    handle = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def ensure(ref, manifest, run=run_command, out=print):
    """Produce one ref's whole toolchain, or publish nothing.

    The CLI is downloaded from the release and runs only after its checksums
    verify against the release workflow's signature — the recipe
    RedHatInsights/hcc-fullsend uses in
    `.github/actions/install-fullsend-cli/action.yml`. The validator and the
    renderer build from the checkout at that same release commit. Everything is
    written to a temporary directory and moved into the cache only when every
    step succeeded, so a failure cannot leave a half-toolchain a later run
    would trust.
    """
    require_release_ref(ref)
    require_platform()
    private_directory(BUILD_ROOT)
    key = cache_key(ref)
    destination = os.path.join(BUILD_ROOT, key)
    with _publish_lock(key):
        if os.path.lexists(destination):
            _require_private(destination, directory=True)
            if _toolchain_complete(destination):
                return _open_toolchain(destination, out)
        require_tools()
        staging = tempfile.mkdtemp(prefix=".build-", dir=BUILD_ROOT)
        try:
            out(f"preparing the pinned toolchain from {ref}")
            try:
                revision = resolve_tag(ref, run)
            except CannotRun as exc:
                raise ToolchainError(
                    f"cannot resolve {ref} to a release commit: {exc}"
                ) from exc
            archive, checksums, bundle = release_assets(ref)
            for asset in (archive, checksums, bundle):
                _download(run, ref, asset, os.path.join(staging, asset))
            _verify_checksums(run, ref, revision, staging)
            _unpack(run, ref, staging, archive)
            source = os.path.join(staging, "source")
            result = run(
                [
                    os.path.join(HACK, "build-fullsend.sh"),
                    "--ref",
                    ref,
                    "--without-cli",
                    "--source-checkout",
                    source,
                    staging,
                    manifest,
                ]
            )
            if result.returncode != EXIT_PASS:
                raise ToolchainError(
                    f"hack/build-fullsend.sh --ref {ref} failed: "
                    + _detail(result)
                )
            os.chmod(source, 0o700)
            recorded = read_text(
                os.path.join(staging, "fullsend-source-revision")
            ).strip()
            if recorded != revision:
                raise ToolchainError(
                    f"{ref} resolved to {revision}, but the checkout is "
                    f"{recorded}"
                )
            _build_programs(run, staging, source, revision)
            require_renderer_pair(staging)
            for name in PROGRAMS:
                path = os.path.join(staging, name)
                if not os.access(path, os.X_OK):
                    raise ToolchainError(f"{path} is not executable")
            os.chmod(staging, 0o700)
            if os.path.lexists(destination):
                shutil.rmtree(destination)
            os.rename(staging, destination)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return _open_toolchain(destination, out)


def operator_token(run=run_command):
    """The operator's token: their environment, `gh`, then their credentials."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(name)
        if value:
            return value
    try:
        result = run(["gh", "auth", "token"])
        if result.returncode == EXIT_PASS and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, ToolMissing):
        pass
    result = run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
    )
    for line in result.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise CannotRun(
        "no GitHub token: set GH_TOKEN or GITHUB_TOKEN, run 'gh auth login', or "
        "put one in the git credential store"
    )


def github_login(token):
    request = urllib.request.Request(
        "https://api.github.com/user",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            login = json.loads(response.read().decode()).get("login")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise IdentityUnreadable(
            f"could not confirm who is authenticated: {exc}"
        ) from exc
    if not login:
        raise IdentityUnreadable(
            "the GitHub API returned no login for this token"
        )
    return login


def identify(token, login):
    """Best-effort identity for `token`; no lookup failure blocks a run."""
    fallback = "identity not readable from GET /user"
    try:
        return Identity(login(token))
    except Exception as exc:
        return Identity(None, f"carrying on with the token; {fallback}: {exc}")


def operator(run=run_command):
    """The best-effort identity and the token to hand the pinned CLI."""
    token = operator_token(run)
    return identify(token, github_login), token


def authenticate(run, operator, out):
    """Print the best-effort identity and return the token for the child process."""
    identity, token = operator(run)
    out(
        f"authenticated as {identity.login}"
        if identity.login
        else identity.note
    )
    return token


def sidecar(manifest):
    path = os.path.join(os.path.dirname(manifest), "expected-drift.yaml")
    return path if os.path.exists(path) else None


def expected_drift_map(manifest):
    """The declarations a reviewed expected-drift.yaml makes, for the tools.

    The file is checked by `check_expected_drift` first, so a declaration the
    validator would reject cannot quietly change a verdict.
    """
    path = sidecar(manifest)
    if path is None:
        return None
    text = read_text(path)
    problems = check_expected_drift.check(text, read_text(manifest))
    if problems:
        raise CannotRun(f"{path} is not a valid declaration: {'; '.join(problems)}")
    doc = yaml.safe_load(text) or {}
    return {
        entry["name"]: [item.get("field") for item in entry.get("fields") or []]
        for entry in doc.get("repos") or []
    }


def read_manifest_ref(manifest):
    """The release ref this manifest pins, or CannotRun when it names none."""
    try:
        return check_fleet_pin.manifest_ref(read_text(manifest))
    except ValueError as exc:
        raise CannotRun(f"{manifest}: {exc}") from exc


def default_base(run):
    result = git(run, "merge-base", "HEAD", "origin/main")
    if result.returncode != EXIT_PASS:
        raise CannotRun(
            "cannot find the merge base with origin/main; run "
            "`git fetch origin main` first, so status judges the same range "
            "as the pull-request gate"
        )
    return result.stdout.strip()


def repo_relative(manifest):
    """The canonical path of a manifest and its path inside the checkout."""
    absolute = os.path.realpath(os.path.abspath(manifest))
    root = os.path.realpath(ROOT)
    if os.path.commonpath([absolute, root]) != root:
        raise CannotRun(
            f"{manifest} is outside {ROOT}; this command needs a manifest in "
            "the repository"
        )
    return absolute, os.path.relpath(absolute, root)


def manifest_dirty(manifest, run):
    """True when the manifest is modified; cannot-check when Git cannot say."""
    _, relative = repo_relative(manifest)
    tracked = git(run, "ls-files", "--error-unmatch", "--", relative)
    if tracked.returncode != EXIT_PASS:
        raise CannotRun(f"{manifest} is not a tracked file in {ROOT}")
    status = git(run, "status", "--porcelain", "--", relative)
    if status.returncode != EXIT_PASS:
        raise CannotRun(f"cannot inspect {manifest}: {status.stderr.strip()}")
    return bool(status.stdout.strip())


def committed_manifest(revision, manifest, run):
    _, relative = repo_relative(manifest)
    listed = git(run, "ls-tree", "-z", "-r", "--name-only", revision, "--", relative)
    if listed.returncode != EXIT_PASS:
        raise CannotRun(
            f"cannot list {relative} at {revision}: {listed.stderr.strip()}"
        )
    if relative not in listed.stdout.split("\0"):
        return None
    shown = git(run, "show", f"{revision}:{relative}")
    if shown.returncode != EXIT_PASS:
        raise CannotRun(
            f"cannot read {relative} at {revision}: {shown.stderr.strip()}"
        )
    return shown.stdout


def _stage_revision(revision, root, wanted, run):
    """Write the `manifests` files at `revision` that `wanted` selects."""
    names = git(run, "ls-tree", "-z", "-r", "--name-only", revision, "--", "manifests")
    if names.returncode != EXIT_PASS:
        raise CannotRun(
            f"cannot list manifests at {revision}: {names.stderr.strip()}"
        )
    paths = {}
    for relative in names.stdout.split("\0"):
        if not relative or not wanted(relative):
            continue
        shown = git(run, "show", f"{revision}:{relative}")
        if shown.returncode != EXIT_PASS:
            raise CannotRun(
                f"cannot read {relative} at {revision}: "
                f"{shown.stderr.strip()}"
            )
        destination = os.path.join(root, relative)
        try:
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with open(destination, "w", encoding="utf-8") as handle:
                handle.write(shown.stdout)
        except OSError as exc:
            raise CannotRun(f"cannot stage {relative}: {exc}") from exc
        paths[relative] = destination
    return paths


def read_git_revision(revision, run):
    """One revision's manifests, parsed by the planner's own strict reader."""
    with tempfile.TemporaryDirectory() as root:
        _stage_revision(
            revision,
            root,
            lambda relative: os.path.basename(relative) == plan_apply.MANIFEST_NAME,
            run,
        )
        try:
            return plan_apply.read_revision(root, revision)
        except plan_apply.CannotPlan as exc:
            raise CannotRun(str(exc)) from exc


def status_payload(manifest, run, out=print, token=None):
    """The pinned CLI's `repos status --json`."""
    build = ensure(read_manifest_ref(manifest), manifest, run, out)
    env = dict(os.environ, GH_TOKEN=token) if token else None
    result = run(
        [
            build.fullsend,
            "repos",
            "status",
            "--json",
            "-f",
            manifest,
        ],
        env=env,
    )
    if not result.stdout.strip():
        raise CannotRun(
            "fullsend repos status produced no JSON: "
            + (result.stderr or "").strip()
        )
    return result.stdout


def live_status(manifest, run, operator, out):
    """Authenticate and return `(exit_status, payload)` for one manifest."""
    token = authenticate(run, operator, out)
    try:
        payload = status_payload(manifest, run, out, token)
    except (CannotRun, ValueError) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK, None
    return EXIT_PASS, payload


def cmd_validate(manifest_paths, run=run_command, out=print):
    if not manifest_paths:
        manifest_paths = all_manifests()
    if not manifest_paths:
        raise CannotRun("no manifest given and none found under manifests/")
    named = list(manifest_paths)
    named_canonical = {os.path.realpath(path) for path in named}
    paths = sorted(
        named_canonical | {os.path.realpath(path) for path in all_manifests()}
    )
    texts = {path: read_text(path) for path in paths}
    agreement = judge_validate(texts)
    if agreement.exit_status:
        out(agreement.text)
        return agreement.exit_status
    build_path = paths[0]
    ref = check_fleet_pin.manifest_ref(texts[build_path])
    build = ensure(ref, build_path, run, out)
    named_texts = {path: texts[os.path.realpath(path)] for path in named}
    expected = {}
    policies = {}
    for path in named:
        if sidecar(path) is not None:
            expected[path] = read_text(sidecar(path))
        policy = os.path.join(os.path.dirname(path), check_shim_policy.POLICY_FILE)
        if os.path.exists(policy):
            policies[path] = read_text(policy)
    checks = []
    for path in named:
        result = run([build.validator, path])
        output = result.stdout + result.stderr
        checks.append((f"validate-manifest {path}", result.returncode, output))
    overlap = run([os.path.join(HACK, "check-manifest-overlap.sh"), *paths])
    checks.append(("overlap", overlap.returncode, overlap.stdout + overlap.stderr))
    verdict = judge_validate(named_texts, expected, checks, policies)
    out(verdict.text)
    return verdict.exit_status


def head_revision(run):
    """The revision `status` judges the working tree against: the checkout."""
    result = git(run, "rev-parse", "HEAD")
    if result.returncode != EXIT_PASS:
        raise CannotRun(f"cannot resolve HEAD: {result.stderr.strip()}")
    return result.stdout.strip()


def write_status_artifact(directory, manifest, base, head, payload, table):
    """Persist the table, the raw payload and both revisions for the next job.

    The pull-request gate writes this and KFLUXDP-1520 reads it instead of
    asking the fleet a second time, so the file names and shapes are a
    contract: `table.txt` is what the driver printed, `payload.json` is the
    bytes `repos status --json` produced, and `revisions.json` names the
    manifest and the two revisions the verdict was made from. `head` is the
    checkout's `HEAD`: on a pull request that is GitHub's merge commit, which
    is the content the table describes, not the branch's last commit.
    """
    _, relative = repo_relative(manifest)
    revisions = {"manifest": relative, "base": base, "head": head}
    contents = {
        "table.txt": table + "\n",
        "payload.json": payload,
        "revisions.json": json.dumps(revisions, indent=2) + "\n",
    }
    try:
        os.makedirs(directory, exist_ok=True)
        for name, body in contents.items():
            with open(os.path.join(directory, name), "w", encoding="utf-8") as fh:
                fh.write(body)
    except OSError as exc:
        raise CannotRun(f"cannot write {directory}: {exc}") from exc


def cmd_status(
    manifest,
    run=run_command,
    operator=operator,
    out=print,
    payload_path=None,
    write=None,
):
    """Judge one manifest change, from a saved payload or a live query."""
    if payload_path is None:
        code, payload_text = live_status(manifest, run, operator, out)
        if code:
            return code
    else:
        try:
            payload_text = read_text(payload_path)
        except CannotRun as exc:
            out(f"problem: {exc}")
            return EXIT_CANNOT_CHECK
    try:
        base_revision = default_base(run)
        base = committed_manifest(base_revision, manifest, run)
        expected = expected_drift_map(manifest)
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    lines = []
    if base is None:
        lines.append(
            "note: the manifest is new against origin/main; judged as an addition"
        )
    verdict = judge_status(read_text(manifest), base, payload_text, expected)
    lines.append(verdict.text)
    table = "\n".join(lines)
    out(table)
    if write is not None:
        try:
            write_status_artifact(
                write,
                manifest,
                base_revision,
                head_revision(run),
                payload_text,
                table,
            )
        except CannotRun as exc:
            out(f"problem: {exc}")
            return EXIT_CANNOT_CHECK
    return verdict.exit_status


def cmd_plan(base, head, run=run_command, out=print):
    try:
        verdict = judge_plan(
            read_git_revision(base, run), read_git_revision(head, run)
        )
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    out(verdict.text)
    return verdict.exit_status


def cmd_drift(
    manifest,
    issues_path=None,
    run_url="local",
    run=run_command,
    operator=operator,
    out=print,
):
    code, payload = live_status(manifest, run, operator, out)
    if code:
        return code
    try:
        issues = [] if issues_path is None else json.loads(read_text(issues_path))
        expected = expected_drift_map(manifest)
    except json.JSONDecodeError as exc:
        out(f"problem: {issues_path} does not parse as JSON: {exc}")
        return EXIT_CANNOT_CHECK
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    verdict = judge_drift(read_text(manifest), payload, run_url, issues, expected)
    out(verdict.text)
    return verdict.exit_status


def parse_tag(remote, tag):
    """The commit a release tag names in fullsend-ai/agents, peeled if needed."""
    peeled = None
    plain = None
    for line in remote.splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        sha, ref = parts
        if ref == f"refs/tags/{tag}^{{}}":
            peeled = sha
        elif ref == f"refs/tags/{tag}":
            plain = sha
    sha = peeled or plain
    if sha and re.fullmatch(r"[0-9a-f]{40}", sha):
        return sha
    return None


def resolve_agents_sha(tag, run=run_command):
    return resolve_tag(tag, run, remote=AGENTS_REMOTE)


def release_fact(run, build, question):
    """One answer from the toolchain's release-facts program.

    Each question is answered by the release's own symbols: the install file
    set, the sandbox image, the manifest fields. A release that cannot answer
    stops the caller instead of falling back to a second definition here.
    """
    result = run([build.facts, question])
    if result.returncode != EXIT_PASS:
        detail = (result.stderr or result.stdout).strip()
        raise CannotRun(
            f"cannot read {question} from the {build.revision} release: "
            f"{detail}"
        )
    return result.stdout.strip()


def local_agents(config_text):
    """Map each local harness source to the agent name that registers it."""
    doc = yaml.safe_load(config_text) or {}
    mapping = {}
    for entry in doc.get("agents") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        source = entry.get("source")
        if not isinstance(source, str):
            continue
        if name is None or name == "":
            # Mirror AgentEntry.DerivedName: a source names its agent.
            path = source.rsplit("#", 1)[0]
            name = os.path.splitext(os.path.basename(path))[0]
        if not isinstance(name, str) or not name:
            continue
        if source.startswith(("http://", "https://")):
            continue
        if source.startswith(".fullsend/"):
            source = source[len(".fullsend/"):]
        mapping[os.path.normpath(source)] = name
    return mapping


def harnesses_with_base(checkout):
    """The (agent, path) pairs whose local harness carries a base: pin."""
    root = os.path.join(checkout, ".fullsend")
    harness_dir = os.path.join(root, "harness")
    if not os.path.isdir(harness_dir):
        return []
    config_path = os.path.join(root, "config.yaml")
    if not os.path.isfile(config_path):
        raise CannotRun(
            f"{checkout} has .fullsend/harness but no .fullsend/config.yaml "
            "to name its agents"
        )
    agents = local_agents(read_text(config_path))
    pairs = []
    try:
        names = sorted(os.listdir(harness_dir))
    except OSError as exc:
        raise CannotRun(f"cannot list {harness_dir}: {exc}") from exc
    for filename in names:
        if not filename.endswith((".yaml", ".yml")):
            continue
        path = os.path.join(harness_dir, filename)
        try:
            doc = yaml.safe_load(read_text(path)) or {}
        except yaml.YAMLError as exc:
            raise CannotRun(f"{path} does not parse as YAML: {exc}") from exc
        if not isinstance(doc, dict) or not isinstance(doc.get("base"), str):
            continue
        source = os.path.normpath(os.path.join("harness", filename))
        agent = agents.get(source)
        if agent is None:
            raise CannotRun(
                f"{path} has a base: pin but no agent in "
                ".fullsend/config.yaml registers it; add the agent or move "
                "the base by hand"
            )
        pairs.append((agent, path))
    return pairs


def harness_diff(path, before, after, checkout):
    relative = os.path.relpath(path, checkout)
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        )
    )


def cmd_pins(manifest, repo, checkout, run=run_command, out=print, build=None):
    if not os.path.isfile(REWRITER):
        out(
            "pins is not available yet: it depends on KFLUXDP-1482. Running "
            "fullsend agent update without the rewriter would move a harness "
            "base ref and leave its digest stale, so the command refuses."
        )
        return EXIT_CANNOT_CHECK
    try:
        doc = check_status.parse_manifest(read_text(manifest), "the manifest")
        entries = check_status.declared_entries(doc, "the manifest")
        if check_status.match_entry(repo, entries, "the manifest") is None:
            out(f"problem: {repo} is not declared in {manifest}")
            return EXIT_CANNOT_CHECK
    except check_status.CannotCheck as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    if not os.path.isdir(checkout):
        out(f"problem: {checkout} is not a directory")
        return EXIT_CANNOT_CHECK
    try:
        tag = read_manifest_ref(manifest)
        build = build or ensure(tag, manifest, run, out)
        image = release_fact(run, build, "sandbox-image")
        if not SANDBOX_IMAGE_RE.fullmatch(image):
            raise CannotRun(
                f"DefaultSandboxImage in the {build.revision} release is not "
                f"a digest-pinned fleet image: {image}"
            )
        pairs = harnesses_with_base(checkout)
        agents_sha = resolve_agents_sha(tag, run) if pairs else None
    except (CannotRun, ValueError) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    before = {path: read_text(path) for _, path in pairs}
    updated = 0
    for agent, _ in pairs:
        result = run(
            [
                build.fullsend,
                "agent",
                "update",
                agent,
                agents_sha,
                "--fullsend-dir",
                os.path.join(checkout, ".fullsend"),
            ]
        )
        if result.stdout.strip():
            out(result.stdout.strip())
        if result.returncode != EXIT_PASS:
            message = (result.stderr or result.stdout).strip()
            out(
                f"problem: fullsend agent update {agent} failed after "
                f"{updated} of {len(pairs)} harness(es); the checkout is "
                f"partially updated: {message}"
            )
            return EXIT_CANNOT_CHECK
        updated += 1
    out("agent update diff:")
    changed = False
    for _, path in pairs:
        after = read_text(path)
        if after == before[path]:
            continue
        changed = True
        out(harness_diff(path, before[path], after, checkout))
    if not changed:
        out("(no harness base or digest changed)")
    result = run(
        [
            sys.executable,
            REWRITER,
            checkout,
            "--tag",
            tag,
            "--commit",
            build.revision,
            "--sandbox-image",
            image,
            "--release-facts",
            build.facts,
        ]
    )
    out("rewriter diff:")
    out(result.stdout.rstrip() or "(no workflow or image pin changed)")
    if result.stderr.strip():
        out(result.stderr.strip())
    if result.returncode not in (EXIT_PASS, EXIT_FAIL):
        out(
            "problem: the rewriter could not check the checkout after agent "
            "update; harness bases are moved, workflow pins are not"
        )
        return EXIT_CANNOT_CHECK
    changed = changed or result.returncode == EXIT_FAIL
    if changed:
        out("checkout updated; review the diffs, then commit or discard them")
        return EXIT_FAIL
    out("nothing to change")
    return EXIT_PASS


class Finding(NamedTuple):
    """One unmanaged file that needs a human, and the rule that named it."""

    path: str
    reason: str
    detail: str = ""


def comments_only(text):
    """True for a file whose every line is blank or a comment, even if empty."""
    return all(
        not line.strip() or line.strip().startswith("#")
        for line in text.splitlines()
    )


def unattributable_ref(line):
    """The `target@ref` a fullsend `uses:` line names with no release tag.

    Not `check_fleet_pin.check_workflow_text`, which compares the ref with the
    fleet pin; this asks only whether any release attributes it, so a ref to
    another release is clean.
    """
    match = check_fleet_pin.REF_RE.match(line)
    if not match:
        return None
    ref = match.group("ref")
    if RELEASE_TAG_RE.match(ref):
        return None
    if check_fleet_pin.FULL_SHA_RE.match(ref) or check_fleet_pin.SHORT_SHA_RE.match(
        ref
    ):
        comment = check_fleet_pin.COMMENT_RE.search(match.group("rest"))
        if comment and RELEASE_TAG_RE.match(comment.group(1)):
            return None
    return f"{match.group('target')}@{ref}"


def loaded(path, text):
    """`text` as YAML, naming `path` when it does not parse."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise yaml.YAMLError(f"{path} does not parse as YAML: {exc}") from exc


def health_findings(files):
    """Every unmanaged file in one repository that a human must fix.

    `files` maps a repository-relative path to its text: the harness files,
    the workflows, and `.fullsend/config.yaml` when the repository has one. A
    path absent from the map was not there. Nothing is fetched here, so the
    checks run without a token.

    A harness or config that does not parse is a YAMLError, and a config
    that is not a mapping is CannotRun: whether a harness is registered cannot
    then be decided, and guessing "no" would hide it.
    """
    config = files.get(fullsend_ownership.CONFIG_PATH)
    registered = set()
    if config is not None:
        doc = loaded(fullsend_ownership.CONFIG_PATH, config)
        if doc is not None and not isinstance(doc, dict):
            raise CannotRun(
                f"{fullsend_ownership.CONFIG_PATH} is not a mapping, so no "
                "agent in it can register a harness"
            )
        registered = set(local_agents(config))
    findings = []
    for path in sorted(files):
        text = files[path]
        if path.startswith(HEALTH_HARNESS + "/") and path.endswith(
            HEALTH_HARNESS_SUFFIXES
        ):
            doc = loaded(path, text)
            if not isinstance(doc, dict) or not isinstance(doc.get("base"), str):
                continue
            source = os.path.normpath(os.path.relpath(path, ".fullsend"))
            if source not in registered:
                findings.append(Finding(path, "orphan-harness"))
        elif path.startswith(HEALTH_WORKFLOWS + "/") and path.endswith(
            check_fleet_pin.WORKFLOW_SUFFIXES
        ):
            if comments_only(text):
                findings.append(Finding(path, "comment-only-workflow"))
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                ref = unattributable_ref(line)
                if ref is not None:
                    findings.append(
                        Finding(
                            path, "unattributable-ref", f"line={lineno} ref={ref}"
                        )
                    )
    return findings


def contents_url(repo, path):
    return (
        f"https://api.github.com/repos/{repo}/contents/"
        + urllib.parse.quote(path, safe="/")
    )


def read_contents(repo, path, token):
    """One file's text from `repo`'s default branch, or None when absent.

    The read `hack/preview-change.py` makes: the contents API with the raw
    media type, so a file over 1 MiB still comes back as text.
    """
    request = urllib.request.Request(
        contents_url(repo, path),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.raw",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise CannotRun(f"GitHub raw {path} in {repo}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CannotRun(f"GitHub raw {path} in {repo}: {exc}") from exc


def read_unmanaged(repo, token):
    """Every unmanaged file `health` judges in `repo`, by path.

    Five to eight calls on a normal repository: the root listing (so a name
    that does not exist, or a repository whose contents this token cannot
    read, is not mistaken for a clean one), the config, a listing and a read
    for each harness file, and a listing and a read for each workflow. A
    directory that is not there is empty; any other failure is CannotRun, so
    a repository that could not be read never reads clean.
    """
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or "") is None:
        raise CannotRun(f"{repo!r} is not an OWNER/REPO name")
    if not isinstance(github_json(contents_url(repo, ""), token), list):
        raise CannotRun(
            f"{repo}: no such repository, or its contents are not visible to "
            "this token"
        )
    files = {}
    config = read_contents(repo, fullsend_ownership.CONFIG_PATH, token)
    if config is not None:
        files[fullsend_ownership.CONFIG_PATH] = config
    for directory, suffixes in (
        (HEALTH_HARNESS, HEALTH_HARNESS_SUFFIXES),
        (HEALTH_WORKFLOWS, check_fleet_pin.WORKFLOW_SUFFIXES),
    ):
        listing = github_json(contents_url(repo, directory), token)
        if listing is None:
            continue
        if not isinstance(listing, list):
            raise CannotRun(f"{repo}: {directory} is not a directory")
        if len(listing) >= HEALTH_LISTING_LIMIT:
            raise CannotRun(
                f"{repo}: {directory} lists {len(listing)} entries; the "
                "contents API stops at 1000, so it cannot be read in full"
            )
        for entry in listing:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name.endswith(suffixes):
                continue
            path = f"{directory}/{name}"
            text = read_contents(repo, path, token)
            if text is None:
                raise CannotRun(f"{repo}: {path} was listed but not readable")
            files[path] = text
    return files


def cmd_health(
    manifest,
    repos=None,
    run=run_command,
    operator=operator,
    out=print,
    read=read_unmanaged,
):
    """The three unmanaged-file checks for one manifest's repositories."""
    try:
        doc = check_status.parse_manifest(read_text(manifest), "the manifest")
        declared = check_status.declared_entries(doc, "the manifest")
        read_manifest_ref(manifest)
    except (check_status.CannotCheck, CannotRun) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    named = bool(repos)
    token = authenticate(run, operator, out)
    findings = 0
    unreadable = False
    for repo in list(repos) if named else sorted(declared):
        if not named and any(char in repo for char in "*?["):
            out(
                f"problem: {repo} is a pattern in {manifest}; name the "
                "repositories it covers"
            )
            out(f"health: repo={repo} could-not-check")
            unreadable = True
            continue
        try:
            entry = check_status.match_entry(repo, declared, "the manifest")
        except check_status.CannotCheck as exc:
            out(f"problem: {exc}")
            return EXIT_CANNOT_CHECK
        if entry is None:
            out(f"problem: {repo} is not declared in {manifest}")
            return EXIT_CANNOT_CHECK
        forge = declared[entry][0]
        if forge != "github":
            out(f"problem: {repo} is declared for {forge}; health reads GitHub")
            out(f"health: repo={repo} could-not-check")
            unreadable = True
            continue
        try:
            found = health_findings(read(repo, token))
        except (CannotRun, yaml.YAMLError) as exc:
            out(f"problem: {exc}")
            out(f"health: repo={repo} could-not-check")
            unreadable = True
            continue
        if not found:
            out(f"health: repo={repo} clean")
        else:
            items = []
            for finding in found:
                item = f"file={finding.path} reason={finding.reason}"
                if finding.detail:
                    item += f" {finding.detail}"
                items.append(item)
            out(
                f"health: repo={repo} problems={len(found)} " + "; ".join(items)
            )
        findings += len(found)
    if unreadable:
        return EXIT_CANNOT_CHECK
    return EXIT_FAIL if findings else EXIT_PASS


FULLSEND_REMOTE = "https://github.com/fullsend-ai/fullsend.git"
TAG_KEY_RE = re.compile(
    r"^v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?$"
)
BREAKING_RE = re.compile(r"^[A-Za-z]+(?:\([^)]*\))?!:")
AGENTS_LINK_RE = re.compile(
    r"fullsend-ai/agents[^\n]{0,80}?(v\d+\.\d+\.\d+)"
)


def parse_remote_tags(text):
    """The release tags named by a `git ls-remote --tags` listing."""
    tags = set()
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        ref = parts[1]
        if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
            tags.add(ref[len("refs/tags/"):])
    return sorted(tags)


def tag_key(tag):
    match = TAG_KEY_RE.match(tag)
    if match is None:
        return None
    core = tuple(int(part) for part in match.groups()[:3])
    prerelease = match.group(4)
    if prerelease is None:
        return core + (1, "")
    return core + (0, prerelease)


def tags_in_range(tags, from_tag, to_tag):
    """Stable release tags after FROM up to and including TO, oldest first."""
    low, high = tag_key(from_tag), tag_key(to_tag)
    if low is None or high is None or low >= high:
        raise CannotRun(
            f"bump range {from_tag} -> {to_tag} is not ordered stable releases"
        )
    selected = [
        tag for tag in tags if (key := tag_key(tag)) and low < key <= high
    ]
    return sorted(selected, key=tag_key)


def breaking_subjects(commits):
    """The conventional `type(scope)!:` subjects in a compare result."""
    found = []
    for commit in commits:
        message = (commit.get("commit") or {}).get("message") or ""
        subject = message.splitlines()[0] if message else ""
        if BREAKING_RE.match(subject):
            found.append((commit.get("sha", "")[:12], subject))
    return found


def agents_tag_from_body(body):
    match = AGENTS_LINK_RE.search(body or "")
    return match.group(1) if match else None


def manifest_ref_at(ref, path, run=run_command):
    result = git(run, "show", f"{ref}:{path}")
    if result.returncode != EXIT_PASS:
        raise CannotRun(f"cannot read {path} at {ref}: {result.stderr.strip()}")
    try:
        return check_fleet_pin.manifest_ref(result.stdout)
    except ValueError as exc:
        raise CannotRun(f"{path} at {ref}: {exc}") from exc


def first_manifest_ref(ref, run=run_command):
    """The ref named by the first manifest at `ref`, in sorted path order."""
    listed = git(run, "ls-tree", "-z", "-r", "--name-only", ref, "--", "manifests")
    if listed.returncode != EXIT_PASS:
        raise CannotRun(f"cannot list manifests at {ref}: {listed.stderr.strip()}")
    paths = sorted(
        path
        for path in listed.stdout.split("\0")
        if path and os.path.basename(path) == "repos.yaml"
    )
    if not paths:
        raise CannotRun(f"{ref} holds no manifests/repos.yaml")
    return manifest_ref_at(ref, paths[0], run)


def resolve_tag(tag, run=run_command, remote=FULLSEND_REMOTE):
    result = run(
        [
            "git",
            "ls-remote",
            "--tags",
            remote,
            f"refs/tags/{tag}",
            f"refs/tags/{tag}^{{}}",
        ]
    )
    if result.returncode != EXIT_PASS:
        raise CannotRun(f"cannot list {remote}: {result.stderr.strip()}")
    sha = parse_tag(result.stdout, tag)
    if sha is None:
        raise CannotRun(f"{remote} has no tag {tag}")
    return sha


def materialize_manifests(ref, root, run=run_command):
    names = git(run, "ls-tree", "-z", "-r", "--name-only", ref, "--", "manifests")
    if names.returncode != EXIT_PASS:
        raise CannotRun(
            f"cannot list manifests at {ref}: {names.stderr.strip()}"
        )
    paths = []
    for relative in names.stdout.split("\0"):
        if not relative or os.path.basename(relative) != "repos.yaml":
            continue
        shown = git(run, "show", f"{ref}:{relative}")
        if shown.returncode != EXIT_PASS:
            raise CannotRun(
                f"cannot read {relative} at {ref}: {shown.stderr.strip()}"
            )
        destination = os.path.join(root, relative)
        try:
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with open(destination, "w", encoding="utf-8") as handle:
                handle.write(shown.stdout)
        except OSError as exc:
            raise CannotRun(f"cannot stage {relative}: {exc}") from exc
        paths.append((relative, destination))
    return paths


def github_json(url, token):
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise CannotRun(f"GitHub API {url}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CannotRun(f"GitHub API {url}: {exc}") from exc


def bump_material(
    from_ref,
    to_ref,
    from_tag,
    to_tag,
    dry_runs,
    staleness,
    releases,
    agents,
    diff,
    added,
    removed,
    breaking,
):
    lines = [
        f"# Bump review material: {from_ref} ({from_tag}) -> "
        f"{to_ref} ({to_tag})",
        "",
        "## Install dry run",
        f"staleness: {staleness}",
        "",
    ]
    for name, code, output in dry_runs:
        lines += [f"### {name}", f"exit: {code}", output or "(no output)", ""]
    lines += ["## Release notes (oldest first)", ""]
    if not releases:
        lines += ["(no releases in range)", ""]
    for (tag, body), (agent_tag, agent_body) in zip(releases, agents):
        lines += [
            f"### {tag}",
            body or "(no release notes)",
            f"### fullsend-ai/agents {agent_tag or '(no link)'}",
            agent_body or "(no agents release notes)",
            "",
        ]
    lines += [
        "## Manifest diff",
        "```diff",
        diff.rstrip() or "(no manifest changes)",
        "```",
        "",
        "## Schema delta",
        "added: " + (", ".join(added) or "(none)"),
        "removed: " + (", ".join(removed) or "(none)"),
    ]
    lines += ["", "## Breaking markers", ""]
    if breaking:
        lines += [f"- {sha} {subject}" for sha, subject in breaking]
    else:
        lines.append("(none)")
    return "\n".join(lines).rstrip() + "\n"


def cmd_bump_review(
    from_ref,
    to_ref,
    run=run_command,
    operator=operator,
    out=print,
    get_json=github_json,
):
    token = authenticate(run, operator, out)
    try:
        changed = git(
            run,
            "diff",
            "--name-only",
            "--diff-filter=d",
            from_ref,
            to_ref,
            "--",
            "manifests",
        )
        if changed.returncode != EXIT_PASS:
            detail = changed.stderr.strip()
            if "bad revision" in detail or "unknown revision" in detail:
                detail += (
                    "\nFROM and TO must be revisions in this repository that "
                    "hold manifests/**/repos.yaml, such as origin/main and the "
                    "bump pull request's head; release tags are not revisions "
                    "here."
                )
            raise CannotRun(f"cannot list the changed manifests: {detail}")
        head_manifests = sorted(
            path
            for path in changed.stdout.splitlines()
            if os.path.basename(path) == "repos.yaml"
        )
        if not head_manifests:
            raise CannotRun(f"the diff {from_ref}..{to_ref} changes no manifest")
        head_manifest = head_manifests[0]
        from_pin = first_manifest_ref(from_ref, run)
        to_pin = manifest_ref_at(to_ref, head_manifest, run)
        if from_pin == to_pin:
            raise CannotRun(f"{from_ref} and {to_ref} pin the same release")
        diff = git(run, "diff", from_ref, to_ref, "--", "manifests")
        if diff.returncode != EXIT_PASS:
            raise CannotRun(f"cannot diff the manifests: {diff.stderr.strip()}")
        tags_result = run(["git", "ls-remote", "--tags", FULLSEND_REMOTE])
        if tags_result.returncode != EXIT_PASS:
            raise CannotRun(f"cannot list {FULLSEND_REMOTE} tags")
        range_tags = tags_in_range(
            parse_remote_tags(tags_result.stdout), from_pin, to_pin
        )
        from_build = ensure(from_pin, head_manifest, run, lambda *a: None)
        build = ensure(to_pin, head_manifest, run, lambda *a: None)
        to_commit = resolve_tag(to_pin, run)
        if build.revision == to_commit:
            staleness = f"fresh (built from {build.revision})"
        else:
            staleness = (
                f"STALE (built from {build.revision}, {to_pin} is "
                f"{to_commit})"
            )
        with tempfile.TemporaryDirectory() as root:
            manifests = materialize_manifests(to_ref, root, run)
            if not manifests:
                raise CannotRun(f"{to_ref} holds no manifests/repos.yaml")
            env = dict(os.environ, GH_TOKEN=token)
            dry_runs = []
            for name, path in manifests:
                result = run(
                    [
                        build.fullsend,
                        "repos",
                        "install",
                        "--dry-run",
                        "-f",
                        path,
                    ],
                    env=env,
                )
                output = (result.stdout + result.stderr).strip()
                dry_runs.append((name, result.returncode, output))
        releases = []
        agents = []
        for tag in range_tags:
            release = get_json(
                "https://api.github.com/repos/fullsend-ai/fullsend/"
                f"releases/tags/{tag}",
                token,
            )
            body = (release or {}).get("body") or ""
            releases.append((tag, body))
            agents_tag = agents_tag_from_body(body)
            if agents_tag is None:
                agents.append((None, ""))
                continue
            agent_release = get_json(
                "https://api.github.com/repos/fullsend-ai/agents/"
                f"releases/tags/{agents_tag}",
                token,
            )
            agents.append(
                (agents_tag, (agent_release or {}).get("body") or "")
            )
        from_fields = release_fact(run, from_build, "schema-fields").splitlines()
        to_fields = release_fact(run, build, "schema-fields").splitlines()
        added = sorted(set(to_fields) - set(from_fields))
        removed = sorted(set(from_fields) - set(to_fields))
        compare = get_json(
            "https://api.github.com/repos/fullsend-ai/fullsend/compare/"
            f"{from_pin}...{to_pin}",
            token,
        )
        if compare is None:
            raise CannotRun(f"cannot compare {from_pin}...{to_pin}")
        breaking = breaking_subjects(compare.get("commits") or [])
    except (CannotRun, ValueError) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    out(
        bump_material(
            from_ref,
            to_ref,
            from_pin,
            to_pin,
            dry_runs,
            staleness,
            releases,
            agents,
            diff.stdout,
            added,
            removed,
            breaking,
        )
    )
    return EXIT_PASS


def kept_drift(
    manifest, repo, checkout, run=run_command, out=print, renderer_dir=None
):
    """The kept-drift decision for one repository, from `hack/keep_drift.py`."""
    try:
        value, reason = keep_drift.keep_drift(
            manifest, repo, checkout, run=run, out=out,
            renderer_dir=renderer_dir,
        )
    except keep_drift.CannotKeep as exc:
        raise CannotRun(str(exc)) from exc
    return Decision(value, reason)


def cmd_converge(
    manifest,
    repo,
    checkout,
    dry_run=False,
    run=run_command,
    operator=operator,
    out=print,
):
    pending = []
    if not os.path.isfile(REWRITER):
        pending.append("KFLUXDP-1482 (the pin rewriter)")
    if pending:
        out("converge is not available yet: it depends on " + ", ".join(pending))
        return EXIT_CANNOT_CHECK
    try:
        keep_drift.require_checkout(checkout, repo, run)
    except keep_drift.CannotKeep as exc:
        out(f"problem: {exc}")
        out(f"converge: repo={repo} decision=leave-open reason=checkout-mismatch")
        return EXIT_CANNOT_CHECK
    try:
        dirty = manifest_dirty(manifest, run)
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    verdict = judge_apply(dirty)
    out(verdict.text)
    if verdict.exit_status:
        out(f"converge: repo={repo} decision=leave-open reason=manifest-refused")
        return verdict.exit_status
    try:
        build = ensure(read_manifest_ref(manifest), manifest, run, out)
        keep_drift.require_renderer(manifest, renderer_dir=build.destination)
        keep_drift.require_targets(
            manifest, repo, checkout, run, out, renderer_dir=build.destination
        )
    except (CannotRun, ValueError, keep_drift.CannotKeep) as exc:
        out(f"problem: {exc}")
        out(f"converge: repo={repo} decision=leave-open reason=renderer-missing")
        return EXIT_CANNOT_CHECK
    try:
        code = cmd_apply(
            manifest,
            run=run,
            operator=operator,
            out=out,
            dry_run_only=dry_run,
            announce_pins=False,
            repo=repo,
        )
    except CannotRun as exc:
        out(f"problem: {exc}")
        out(f"converge: repo={repo} decision=leave-open reason=install-failed")
        return EXIT_CANNOT_CHECK
    if code:
        out(f"converge: repo={repo} decision=leave-open reason=install-failed")
        return EXIT_CANNOT_CHECK
    if dry_run:
        out(f"converge: repo={repo} decision=pending reason=dry-run")
        return EXIT_PASS
    try:
        code = cmd_pins(manifest, repo, checkout, run=run, out=out)
    except CannotRun as exc:
        out(f"problem: {exc}")
        out(f"converge: repo={repo} decision=leave-open reason=pins-failed")
        return EXIT_CANNOT_CHECK
    if code not in (EXIT_PASS, EXIT_FAIL):
        out(f"converge: repo={repo} decision=leave-open reason=pins-failed")
        return EXIT_CANNOT_CHECK
    try:
        build = ensure(read_manifest_ref(manifest), manifest, run, out)
        decision = kept_drift(
            manifest, repo, checkout, run=run, out=out,
            renderer_dir=build.destination,
        )
    except CannotRun as exc:
        out(f"problem: {exc}")
        out(f"converge: repo={repo} decision=leave-open reason=decision-failed")
        return EXIT_CANNOT_CHECK
    if not isinstance(decision, Decision):
        out("problem: the kept-drift decision is not a Decision")
        out(f"converge: repo={repo} decision=leave-open reason=decision-failed")
        return EXIT_CANNOT_CHECK
    value = decision.decision
    if value not in (DECISION_CLOSE, DECISION_OPEN):
        value = DECISION_OPEN
    reason = decision.reason
    if not re.fullmatch(r"[a-z0-9-]+", reason or ""):
        reason = "unreported"
    out(f"converge: repo={repo} decision={value} reason={reason}")
    if value == DECISION_CLOSE:
        out("next: close the pull request")
    else:
        out("next: commit the branch, then merge the pull request")
    return EXIT_PASS


def cmd_apply(
    manifest,
    run=run_command,
    operator=operator,
    out=print,
    dry_run_only=False,
    announce_pins=True,
    repo=None,
):
    token = authenticate(run, operator, out)
    try:
        dirty = manifest_dirty(manifest, run)
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    verdict = judge_apply(dirty)
    out(verdict.text)
    if verdict.exit_status:
        return verdict.exit_status
    try:
        absolute, _ = repo_relative(manifest)
        pin = read_manifest_ref(manifest)
        build = ensure(pin, manifest, run, out)
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    fullsend = build.fullsend
    env = dict(os.environ, GH_TOKEN=token)
    dry_run, install = install_commands(fullsend, absolute, repo)
    result = run(dry_run, env=env)
    if result.stdout.strip():
        out(result.stdout.strip())
    if result.returncode != EXIT_PASS:
        if result.stderr.strip():
            out(result.stderr.strip())
        return result.returncode
    if dry_run_only:
        out("dry run only; the real install was not run")
        return EXIT_PASS
    try:
        if manifest_dirty(manifest, run):
            out(
                "refusing: the manifest changed during the dry run; run apply "
                "again so the install sees what the dry run saw"
            )
            return EXIT_FAIL
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    result = run(install, env=env)
    if result.stdout.strip():
        out(result.stdout.strip())
    if result.returncode != EXIT_PASS:
        if result.stderr.strip():
            out(result.stderr.strip())
        return result.returncode
    out("manifest after install:")
    diff = git(run, "diff", "--", manifest).stdout.rstrip()
    out(diff or "no change to the manifest")
    if announce_pins:
        out(
            f"next: run `pins {manifest} OWNER/REPO CHECKOUT` on each branch "
            "install opened; local apply stops before the pins install does "
            "not write"
        )
    return EXIT_PASS


def cmd_toolchain(manifest, run=run_command, out=print):
    """Produce one ref's toolchain and report where it landed."""
    ref = read_manifest_ref(manifest)
    build = ensure(ref, manifest, run, out)
    out(f"toolchain: {build.destination}")
    out(f"ref: {ref}")
    out(f"commit: {build.revision}")
    export_github_output(
        {"destination": build.destination, "ref": ref, "commit": build.revision}
    )
    return EXIT_PASS


def cmd_fixup(manifest, repo, checkout, run=run_command, out=print):
    """Apply one repository's shim policy and report the converge decision."""
    try:
        build = ensure(read_manifest_ref(manifest), manifest, run, out)
        decision = kept_drift(
            manifest, repo, checkout, run=run, out=out,
            renderer_dir=build.destination,
        )
    except CannotRun as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    out(f"fixup: repo={repo} decision={decision.decision} reason={decision.reason}")
    return EXIT_PASS


CLONE_HELPER = (
    '!f() { echo username=x-access-token; echo "password=$GH_TOKEN"; }; f'
)


def _token_run(run, token):
    """Run git with the operator's token in its environment.

    The clone's credential helper reads `$GH_TOKEN`; passing it only to git
    keeps the token out of the command line, out of every printed error, and
    out of the renderer's environment.
    """

    def wrapped(command, **kwargs):
        if command and command[0] == "git":
            env = dict(kwargs.pop("env", None) or os.environ)
            env["GH_TOKEN"] = token
            kwargs["env"] = env
        return run(command, **kwargs)

    return wrapped


@contextlib.contextmanager
def _clone_checkout(repo, run, token):
    """A throwaway `--depth 1` clone of `repo` in a private `$TMPDIR` dir.

    `fullsend repos install` rewrites the file it is handed even on a no-op, so
    every render happens here, never in the working tree. Each invocation gets
    its own private (0700) directory, so concurrent runs cannot share or race
    it, and the directory is removed when the caller is done.
    """
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or "") is None:
        raise CannotRun(f"{repo!r} is not an OWNER/REPO name")
    parent = tempfile.mkdtemp(prefix=repo.replace("/", "-") + "-")
    path = os.path.join(parent, "repo")
    try:
        url = f"https://github.com/{repo}.git"
        result = run(
            [
                "git",
                "-c",
                f"credential.helper={CLONE_HELPER}",
                "clone",
                "--depth",
                "1",
                "--no-tags",
                url,
                path,
            ],
            env=dict(os.environ, GH_TOKEN=token),
        )
        if result.returncode != EXIT_PASS:
            raise CannotRun(f"cannot clone {repo}: {result.stderr.strip()}")
        configured = run(
            [
                "git",
                "-C",
                path,
                "config",
                "--local",
                "credential.helper",
                CLONE_HELPER,
            ]
        )
        if configured.returncode != EXIT_PASS:
            raise CannotRun(
                f"cannot configure the clone of {repo}: "
                f"{configured.stderr.strip()}"
            )
        yield path
    finally:
        shutil.rmtree(parent, ignore_errors=True)


def _mapping_value(node, key):
    """The value node a mapping node gives `key`, or None."""
    if not isinstance(node, yaml.MappingNode):
        return None
    for name, value in node.value:
        if isinstance(name, yaml.ScalarNode) and name.value == key:
            return value
    return None


def _pin_scalar(pin, style):
    """`pin` as a YAML scalar, quoted in the style the manifest already uses."""
    if style == '"':
        return json.dumps(pin)
    if style == "'":
        return "'" + pin.replace("'", "''") + "'"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/+-]*", pin):
        return pin
    return json.dumps(pin)


def _only_the_pin_changed(text, variant, pin):
    """Whether `variant` loads as `text` with only `github.fullsend_ref` moved.

    A scalar's byte span can carry an anchor or a block style the splice
    cannot keep, and the variant is the file the probe reads: an edit that
    changes anything else is refused, so the report never judges a manifest
    the operator did not write.
    """
    try:
        before = yaml.safe_load(text)
        after = yaml.safe_load(variant)
    except yaml.YAMLError:
        return False
    if not isinstance(before, dict):
        return False
    github = before.get("github")
    if not isinstance(github, dict):
        return False
    github["fullsend_ref"] = pin
    return after == before


def _pin_variant_text(text, pin):
    """`text` with only the value of `github.fullsend_ref` replaced by `pin`.

    The scalar's own byte span is spliced, so every comment, every key order
    and every other value survives byte for byte: the variant is the manifest
    under review with one value changed, not this program's re-serialisation
    of it. Raises ValueError with what is wrong when the text cannot be
    re-pinned that way.
    """
    try:
        root = yaml.compose(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"does not parse as YAML: {exc}") from exc
    ref = _mapping_value(_mapping_value(root, "github"), "fullsend_ref")
    if not isinstance(ref, yaml.ScalarNode):
        raise ValueError("has no github.fullsend_ref scalar")
    variant = (
        text[: ref.start_mark.index]
        + _pin_scalar(pin, ref.style)
        + text[ref.end_mark.index :]
    )
    if not _only_the_pin_changed(text, variant, pin):
        raise ValueError("cannot be re-pinned without changing another value")
    return variant


def _pin_variant(manifest, pin):
    """A temporary manifest whose only change is `github.fullsend_ref`.

    The pin bump review holds the manifests constant and varies the CLI, so
    the head manifest is rendered once at each side's pin. The variant and its
    sidecars live in a throwaway directory, so overriding a pin never writes
    beside the manifest it was given.

    The managed config header cannot make the variant incomparable with the
    repository manifest. In v0.57.1, `fullsend repos` writes the
    `# Source manifest:` line only for a manifest loaded from an HTTPS URL
    (internal/repos/managed_config.go, `sanitizeManifestSource`), and the
    render probe is handed a local path on both sides, so both render the
    ownership marker alone: the variant identifies itself by the bytes it
    keeps, not by a path.
    """
    if read_manifest_ref(manifest) == pin:
        return manifest, None
    try:
        body = _pin_variant_text(read_text(manifest), pin)
    except ValueError as exc:
        raise CannotRun(f"{manifest} {exc}") from exc
    directory = tempfile.mkdtemp(prefix="review-pin-")
    path = os.path.join(directory, os.path.basename(manifest))
    try:
        with open(path, "w", encoding="utf-8") as output:
            output.write(body)
        source_dir = os.path.dirname(os.path.abspath(manifest))
        for name in (keep_drift.EXPECTED_FILE, keep_drift.POLICY_FILE):
            source = os.path.join(source_dir, name)
            if os.path.exists(source):
                shutil.copyfile(source, os.path.join(directory, name))
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return path, directory


def _changed_paths(run, checkout):
    result = run(
        [
            "git",
            "-C",
            checkout,
            "diff",
            "--cached",
            "--name-only",
            "--diff-filter=ACMRT",
            "-z",
        ]
    )
    if result.returncode != EXIT_PASS:
        raise CannotRun(f"cannot list the checkout diff: {result.stderr.strip()}")
    return [path for path in result.stdout.split("\0") if path]


def _pins_lines(notes):
    """Every stripped line of the notes; one note may hold a whole blob."""
    return [line.strip() for note in notes for line in note.splitlines()]


def pins_failure_reason(notes):
    """The most specific reason the pins step could not check the checkout.

    The rewriter names each file and cause on an indented ``FAIL`` line, or
    on an ``error:`` line when the checkout cannot be inspected, and
    ``cmd_pins`` prints its own ``problem:`` wrapper last. The detail wins;
    the wrapper rides along as context because it says what was left moved.
    """
    lines = _pins_lines(notes)
    details = [
        line[len(prefix):]
        for line in lines
        for prefix in ("FAIL ", "error: ")
        if line.startswith(prefix)
    ]
    wrapper = next(
        (
            line[len("problem:"):].strip()
            for line in reversed(lines)
            if line.startswith("problem:")
        ),
        "",
    )
    if details:
        detail = "; ".join(details)
        return f"{detail} ({wrapper})" if wrapper else detail
    return wrapper or "pins could not check"


def preview_tree(
    manifest, repo, checkout, pin=None, run=run_command, out=print
):
    """Render, pins and fix-up in one checkout; never install.

    The ordering mirrors `converge` with the writer swapped: render, then the
    pins install does not write, then the shim-policy fix-up and the same
    decision against the remote default branch. The plain render is written
    first, so a repository with no policy entry stays byte-identical to it.

    A failure to *attempt* the render (toolchain, pins, git) is `checked=False`
    and is reported as a gap; a rendered manifest the pinned CLI rejects is
    `checked=True` and is a verdict about the change.
    """
    notes = []

    def note(text):
        notes.append(text)
        out(text)

    def failure(error, *, parsed, checked):
        return Preview(
            ok=False,
            parsed=parsed,
            decision="",
            diff="",
            error=error,
            files={},
            notes=tuple(notes),
            removals=(),
            checked=checked,
        )

    variant = None
    try:
        target = manifest
        if pin is not None and read_manifest_ref(manifest) != pin:
            target, variant = _pin_variant(manifest, pin)
        ref = pin or read_manifest_ref(target)
        try:
            build = ensure(ref, target, run, out)
        except ToolchainError as exc:
            return failure(str(exc), parsed=False, checked=False)
        validation = run([build.validator, target])
        if validation.returncode != EXIT_PASS:
            error = (validation.stdout + validation.stderr).strip()
            return failure(
                error or f"{target} does not validate at {ref}",
                parsed=False,
                checked=True,
            )
        try:
            rendered, removals = keep_drift.render_managed(
                target,
                repo,
                checkout,
                run=run,
                out=note,
                renderer_dir=build.destination,
            )
        except SystemExit as exc:
            return failure(str(exc.code), parsed=True, checked=True)
        except (keep_drift.CannotKeep, ValueError) as exc:
            return failure(str(exc), parsed=True, checked=True)
        except CannotRun as exc:
            return failure(str(exc), parsed=True, checked=False)
        try:
            keep_drift.write_updates(
                checkout, rendered, sorted(rendered), out=note
            )
        except keep_drift.CannotKeep as exc:
            return failure(str(exc), parsed=True, checked=False)
        pins_notes = []
        code = cmd_pins(
            target, repo, checkout, run=run, out=pins_notes.append, build=build
        )
        if code not in (EXIT_PASS, EXIT_FAIL):
            for line in pins_notes:
                note(line)
            return failure(
                pins_failure_reason(pins_notes), parsed=True, checked=False
            )
        for line in _pins_lines(pins_notes):
            if line.startswith(("problem:", "FAIL ")):
                note(line)
        try:
            decision = kept_drift(
                target,
                repo,
                checkout,
                run=run,
                out=note,
                renderer_dir=build.destination,
            )
        except CannotRun as exc:
            return failure(str(exc), parsed=True, checked=False)
        staged = run(["git", "-C", checkout, "add", "-A"])
        if staged.returncode != EXIT_PASS:
            return failure(
                staged.stderr.strip() or "cannot stage the checkout",
                parsed=True,
                checked=False,
            )
        shown = run(
            [
                "git",
                "-C",
                checkout,
                "diff",
                "--cached",
                "--no-color",
                "--no-ext-diff",
            ]
        )
        if shown.returncode != EXIT_PASS:
            return failure(
                shown.stderr.strip() or "cannot read the checkout diff",
                parsed=True,
                checked=False,
            )
        files = {
            path: read_text(os.path.join(checkout, path))
            for path in _changed_paths(run, checkout)
        }
        if removals:
            phrase = "removal-to-deliver"
        elif decision.decision == DECISION_CLOSE:
            phrase = "nothing-to-deliver"
        else:
            phrase = "kept-differences"
        return Preview(
            ok=True,
            parsed=True,
            decision=phrase,
            diff=shown.stdout,
            error="",
            files=files,
            notes=tuple(notes),
            removals=tuple(removals),
        )
    except ToolchainError as exc:
        return failure(str(exc), parsed=False, checked=False)
    except keep_drift.CannotKeep as exc:
        return failure(str(exc), parsed=True, checked=True)
    except CannotRun as exc:
        return failure(str(exc), parsed=True, checked=False)
    finally:
        if variant:
            shutil.rmtree(variant, ignore_errors=True)


def cmd_preview(
    manifest, repo, write=None, run=run_command, operator=operator, out=print
):
    """Render what converge would deliver for one repository, into a clone."""
    token = authenticate(run, operator, out)
    run = _token_run(run, token)
    try:
        with _clone_checkout(repo, run, token) as checkout:
            result = preview_tree(manifest, repo, checkout, run=run, out=out)
            if result.diff:
                out(result.diff.rstrip())
            if write and result.ok:
                keep_drift.write_updates(
                    write,
                    result.files,
                    sorted(result.files),
                    out=out,
                    announce="written",
                )
                for path in result.removals:
                    out(f"{path}: --write does not stage deletions; remove it")
    except (CannotRun, keep_drift.CannotKeep) as exc:
        out(f"problem: {exc}")
        out(f"preview: repo={repo} decision=could-not-check")
        return EXIT_CANNOT_CHECK
    if not result.ok:
        out(f"problem: {result.error}")
        out(f"preview: repo={repo} decision=could-not-check")
        return EXIT_CANNOT_CHECK
    if result.removals:
        out(f"preview: repo={repo} decision=removal-to-deliver")
        return EXIT_FAIL
    if result.decision == "nothing-to-deliver":
        out(f"preview: repo={repo} decision=nothing-to-deliver")
        return EXIT_PASS
    out(f"preview: repo={repo} decision=diff-to-deliver")
    return EXIT_FAIL


def _materialize_revision(ref, root, run=run_command):
    """Every manifest and sidecar at `ref`, written under `root`."""
    paths = _stage_revision(
        ref,
        root,
        lambda relative: relative.endswith((".yaml", ".yml")),
        run,
    )
    if not any(
        os.path.basename(path) == plan_apply.MANIFEST_NAME for path in paths
    ):
        raise CannotRun(f"{ref} holds no manifests/{plan_apply.MANIFEST_NAME}")
    return paths


def _render_side(manifest, repo, pin, token, run, out=lambda text: None):
    """One side of a review: the render set the classifier reads, and notes."""
    if manifest is None:
        return (
            review.RenderSet(
                parsed=True,
                ok=False,
                files={},
                error="the repository is not declared in this revision",
            ),
            (),
        )
    try:
        with _clone_checkout(repo, run, token) as checkout:
            result = preview_tree(
                manifest, repo, checkout, pin=pin, run=run, out=out
            )
    except CannotRun as exc:
        return review.RenderSet(False, False, {}, str(exc), checked=False), ()
    return (
        review.RenderSet(
            result.parsed,
            result.ok,
            result.files,
            result.error,
            removals=result.removals,
            checked=result.checked,
        ),
        result.notes,
    )


def _review_repository(touch, axis, base, head, render):
    if touch.change == "removed":
        return review.RepoVerdict(
            review.VERDICT_CHANGES,
            None,
            False,
            "removed from the head manifest; nothing to render",
        )
    head_manifest = head.paths.get(touch.manifest) if touch.manifest else None
    if head_manifest is None:
        return review.RepoVerdict(
            review.VERDICT_BREAKS,
            None,
            False,
            f"the head revision does not declare {touch.name}",
        )
    if axis == review.AXIS_PIN:
        base_manifest = head_manifest
    else:
        base_manifest = (
            base.paths.get(touch.manifest_before)
            if touch.manifest_before
            else None
        )
    base_set, base_notes = render(base_manifest, base.pin)
    head_set, head_notes = render(head_manifest, head.pin)
    verdict = review.classify(axis, base_set, head_set)
    if any(
        keep_drift.REMOVAL_MARKER in note
        for note in base_notes + head_notes
    ):
        note = "a planned removal is reported, not applied"
        verdict = verdict._replace(
            detail=note if not verdict.detail else f"{verdict.detail}; {note}"
        )
    return verdict


def _policy_texts(paths):
    """The `shim-policy.yaml` text beside each materialized manifest."""
    texts = {}
    for relative, local in paths.items():
        if os.path.basename(relative) != plan_apply.MANIFEST_NAME:
            continue
        policy = os.path.join(os.path.dirname(local), keep_drift.POLICY_FILE)
        texts[relative] = read_text(policy) if os.path.exists(policy) else None
    return texts


def cmd_review(
    base, head, fmt="md", run=run_command, operator=operator, out=print
):
    """Render two revisions and classify the change per touched repository."""
    try:
        base_docs = read_git_revision(base, run)
        head_docs = read_git_revision(head, run)
        axis = review.detect_axis(base_docs, head_docs)
        base_pin = review.agreed_ref(base_docs)
        head_pin = review.agreed_ref(head_docs)
    except (CannotRun, plan_apply.CannotPlan, review.CannotReview) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    try:
        with tempfile.TemporaryDirectory() as base_root:
            with tempfile.TemporaryDirectory() as head_root:
                base_side = Side(
                    _materialize_revision(base, base_root, run), base_pin
                )
                head_side = Side(
                    _materialize_revision(head, head_root, run), head_pin
                )
                touches = review.touched(
                    base_docs,
                    head_docs,
                    _policy_texts(base_side.paths),
                    _policy_texts(head_side.paths),
                )
                renderable = any(
                    touch.change != "removed" for touch in touches
                )
                if renderable:
                    token = authenticate(
                        run,
                        operator,
                        lambda text: print(text, file=sys.stderr),
                    )
                    run = _token_run(run, token)
                else:
                    token = None

                def renderer(repo):
                    return lambda manifest, pin: _render_side(
                        manifest, repo, pin, token, run, lambda text: None
                    )

                rows = []
                for touch in touches:
                    verdict = _review_repository(
                        touch,
                        axis,
                        base_side,
                        head_side,
                        renderer(touch.name),
                    )
                    rows.append((touch, verdict))
    except (CannotRun, review.CannotReview) as exc:
        out(f"problem: {exc}")
        return EXIT_CANNOT_CHECK
    notes = []
    if axis == review.AXIS_PIN and (
        any(touch.change not in ("settings", "removed") for touch in touches)
        or review.other_settings_changed(base_docs, head_docs)
    ):
        notes.append(
            "This range also edits declarations, manifest-wide settings or "
            "shim policy. The pin axis holds the head manifests constant on "
            "both sides, so those edits are not isolated; review the config "
            "change as a separate range."
        )
    report = review.build_report(
        base, head, axis, base_pin, head_pin, rows, notes
    )
    out(review.to_json(report) if fmt == "json" else review.to_markdown(report))
    return review.exit_status(report)


def cmd_review_comment(
    status,
    base,
    head,
    head_sha,
    health_path=None,
    health_exit=None,
    event=None,
    gate_sha=None,
    run=run_command,
    out=print,
):
    """Compose the pull-request comment from the gate's artifact.

    The gate already ran `repos status` for this change, so this reads what
    it published and what `fleet health` found instead of rendering a second
    time. An input it cannot read is a sentence in the comment, never a
    traceback and never a second query.
    """
    try:
        artifact = review.read_artifact(status)
    except OSError:
        artifact = []
    # A pull request's gate reads its merge commit, which the review labels
    # with the branch head on purpose. Every other event runs the gate on
    # whatever revision the workflow checked out, so a dispatch from another
    # branch would post that branch's table under this pull request's head.
    if event and event != "pull_request" and gate_sha and gate_sha != head_sha:
        artifact = [
            report._replace(
                payload=None,
                table="",
                issue=(
                    f"the gate read {gate_sha}, not the reviewed head "
                    f"{head_sha}; dispatch the pull request's own branch to "
                    "review it"
                ),
            )
            for report in artifact
        ]
    try:
        axis = review.detect_axis(
            read_git_revision(base, run), read_git_revision(head, run)
        )
    except (CannotRun, review.CannotReview):
        axis = None
    try:
        text = read_text(health_path) if health_path else ""
    except CannotRun:
        text = ""
    code = None if health_exit in (None, "") else int(health_exit)
    out(
        review.compose_comment(
            artifact, review.parse_health(text, code), axis, head_sha
        )
    )
    return EXIT_PASS


def main(argv):
    parser = argparse.ArgumentParser(
        description="Run the local fullsend operator loop."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        "validate", help="pin-agreement, overlap, expected drift, validator"
    )
    validate.add_argument(
        "manifests", nargs="*", help="defaults to every manifests/**/repos.yaml"
    )
    status = commands.add_parser(
        "status", help="repos status --json, rendered as drift"
    )
    status.add_argument("manifest")
    status.add_argument(
        "--payload",
        help="judge a saved `repos status --json` instead of querying the fleet",
    )
    status.add_argument(
        "--write",
        metavar="DIR",
        help="persist table.txt, payload.json and revisions.json in DIR",
    )
    plan = commands.add_parser("plan", help="what a branch would touch")
    plan.add_argument("base")
    plan.add_argument("head")
    apply = commands.add_parser("apply", help="install --dry-run, then install")
    apply.add_argument("manifest")
    drift = commands.add_parser("drift", help="what the nightly report would do")
    drift.add_argument("manifest")
    drift.add_argument("--issues", help="JSON list of the existing drift issues")
    drift.add_argument(
        "--run-url", default="local", help="the run that observed the status"
    )
    bump_review = commands.add_parser(
        "bump-review", help="gather the material for a fullsend bump review"
    )
    bump_review.add_argument("from_ref")
    bump_review.add_argument("to_ref")
    converge = commands.add_parser(
        "converge", help="install, pins and kept-drift in order"
    )
    converge.add_argument("manifest")
    converge.add_argument("repo")
    converge.add_argument("checkout")
    converge.add_argument(
        "--dry-run", action="store_true", help="stop after the install dry run"
    )
    pins = commands.add_parser(
        "pins", help="move the pins install does not manage (waits for 1482)"
    )
    pins.add_argument("manifest")
    pins.add_argument("repo")
    pins.add_argument("checkout")
    toolchain = commands.add_parser(
        "toolchain",
        help="download and verify the CLI, build the validator and renderer",
    )
    toolchain.add_argument("manifest")
    fixup = commands.add_parser(
        "fixup", help="apply the shim policy and report the kept-drift verdict"
    )
    fixup.add_argument("manifest")
    fixup.add_argument("repo")
    fixup.add_argument("checkout")
    preview = commands.add_parser(
        "preview", help="render what converge would deliver for one repository"
    )
    preview.add_argument("manifest")
    preview.add_argument("repo")
    preview.add_argument(
        "--write", help="write the deliverable into DIR; never commits"
    )
    health = commands.add_parser(
        "health", help="the three checks over files fullsend does not manage"
    )
    health.add_argument("manifest")
    health.add_argument(
        "repos", nargs="*", help="defaults to every repository the manifest declares"
    )
    fleet_review = commands.add_parser(
        "review", help="render two revisions and classify the change"
    )
    fleet_review.add_argument("base")
    fleet_review.add_argument("head")
    fleet_review.add_argument(
        "--format", choices=("md", "json"), default="md"
    )
    review_comment = commands.add_parser(
        "review-comment",
        help="compose the pull-request comment from the status gate artifact",
    )
    review_comment.add_argument(
        "--status", required=True, help="the downloaded status-gate artifact"
    )
    review_comment.add_argument("--base", required=True, help="the base revision")
    review_comment.add_argument("--head", required=True, help="the head revision")
    review_comment.add_argument(
        "--head-sha", required=True, help="the head the comment names"
    )
    review_comment.add_argument("--health", help="`fleet health` output")
    review_comment.add_argument(
        "--health-exit", help="the status `fleet health` exited with"
    )
    review_comment.add_argument(
        "--event",
        help="the event that runs the review; a pull request gate reads its "
        "merge commit, every other event reads what was checked out",
    )
    review_comment.add_argument(
        "--gate-sha", help="the revision the gate checked out"
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            return cmd_validate(args.manifests)
        if args.command == "status":
            return cmd_status(
                args.manifest, payload_path=args.payload, write=args.write
            )
        if args.command == "plan":
            return cmd_plan(args.base, args.head)
        if args.command == "apply":
            return cmd_apply(args.manifest)
        if args.command == "drift":
            return cmd_drift(args.manifest, args.issues, args.run_url)
        if args.command == "pins":
            return cmd_pins(args.manifest, args.repo, args.checkout)
        if args.command == "bump-review":
            return cmd_bump_review(args.from_ref, args.to_ref)
        if args.command == "toolchain":
            return cmd_toolchain(args.manifest)
        if args.command == "converge":
            return cmd_converge(
                args.manifest,
                args.repo,
                args.checkout,
                dry_run=args.dry_run,
            )
        if args.command == "preview":
            return cmd_preview(
                args.manifest, args.repo, write=args.write
            )
        if args.command == "health":
            return cmd_health(args.manifest, args.repos)
        if args.command == "review":
            return cmd_review(args.base, args.head, fmt=args.format)
        if args.command == "review-comment":
            return cmd_review_comment(
                args.status,
                args.base,
                args.head,
                args.head_sha,
                health_path=args.health,
                health_exit=args.health_exit,
                event=args.event,
                gate_sha=args.gate_sha,
            )
        return cmd_fixup(args.manifest, args.repo, args.checkout)
    except CannotRun as exc:
        print(f"problem: {exc}")
        return EXIT_CANNOT_CHECK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
