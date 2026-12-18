"""Tests for the shared local/CI driver, hack/fleet.py.

Two seams per command: the entry point (does the file and process I/O) and the
delegation function it calls (text in, verdict and exit status out, no I/O).
The delegation tests patch a rule inside a hack/ tool and expect the wrapper's
verdict to move with it, so a copied rule fails them.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(HACK)
_spec = importlib.util.spec_from_file_location(
    "fleet", os.path.join(HACK, "fleet.py")
)
fleet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fleet)

NAME = "konflux-ci/x"
RELATIVE = "manifests/konflux-ci/repos.yaml"


def manifest(ref="v0.57.1", runner_tags=None, tracker_repo=NAME, roles=None):
    config = {
        "version": "1",
        "tracker": {"github": {"allowed_targets": {"repos": [tracker_repo]}}},
    }
    if roles is not None:
        config["roles"] = list(roles)
    github = {
        "mint_url": "https://mint.fullsend.sh",
        "fullsend_ref": ref,
        "repos": [{"name": NAME, "config": config}],
    }
    if runner_tags is not None:
        github["runner_tags"] = runner_tags
    return json.dumps({"version": 1, "github": github})


def payload(fields=(), installed=True, name=NAME):
    owner, repo = name.split("/", 1)
    return json.dumps(
        {
            "repos": [
                {
                    "owner": owner,
                    "repo": repo,
                    "forge": "github",
                    "installed": installed,
                    "drifts": [
                        {"field": field, "expected": "a", "actual": "b"}
                        for field in fields
                    ],
                }
            ]
        }
    )


class ValidateTests(unittest.TestCase):
    def test_a_manifest_matching_the_pin_and_its_checks_passes(self):
        verdict = fleet.judge_validate({"repos.yaml": manifest()})
        self.assertEqual(verdict.exit_status, 0)
        self.assertIn("verdict: pass", verdict.text)

    def test_a_manifest_pinned_elsewhere_fails(self):
        verdict = fleet.judge_validate(
            {
                "a.yaml": manifest(),
                "b.yaml": manifest(),
                "repos.yaml": manifest("v0.56.1"),
            }
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("pin-agreement", verdict.text)
        self.assertIn("is not the agreed", verdict.text)

    def test_the_pin_rule_is_the_tools_not_the_wrappers(self):
        """Change the tool's rule and the wrapper's verdict changes with it."""
        failing = fleet.judge_validate(
            {
                "a.yaml": manifest(),
                "b.yaml": manifest(),
                "repos.yaml": manifest("v0.56.1"),
            }
        )
        self.assertEqual(failing.exit_status, 1)
        with mock.patch.object(
            fleet.check_fleet_pin, "check_agreement", return_value=[]
        ):
            passing = fleet.judge_validate(
                {
                    "a.yaml": manifest(),
                    "b.yaml": manifest(),
                    "repos.yaml": manifest("v0.56.1"),
                }
            )
        self.assertEqual(passing.exit_status, 0)

    def test_a_failing_expected_drift_file_fails(self):
        text = "repos:\n  - name: konflux-ci/not-declared\n"
        verdict = fleet.judge_validate(
            {"repos.yaml": manifest()}, {"repos.yaml": text}
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("not declared", verdict.text)

    def test_a_failing_shim_policy_fails(self):
        policy = (
            "version: 1\nrepos:\n"
            "  - name: konflux-ci/not-declared\n"
            "    file: .github/workflows/fullsend.yaml\n"
        )
        verdict = fleet.judge_validate(
            {"repos.yaml": manifest()}, policies={"repos.yaml": policy}
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("not declared", verdict.text)

    def test_a_shim_declaration_without_a_policy_fails_locally(self):
        expected = (
            "version: 1\nrepos:\n"
            f"  - name: {NAME}\n    fields:\n"
            "      - field: .github/workflows/fullsend.yaml\n"
            "        reason: held\n"
        )
        verdict = fleet.judge_validate(
            {"repos.yaml": manifest()}, {"repos.yaml": expected}
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("has no policy entry", verdict.text)

    def test_a_shim_policy_without_a_declaration_fails(self):
        policy = (
            "version: 1\nrepos:\n"
            f"  - name: {NAME}\n"
            "    file: .github/workflows/fullsend.yaml\n"
            "    runs_on: ubuntu-26.04\n"
        )
        verdict = fleet.judge_validate(
            {"repos.yaml": manifest()}, policies={"repos.yaml": policy}
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("no expected-drift declaration", verdict.text)

    def test_a_failing_cli_check_fails(self):
        verdict = fleet.judge_validate(
            {"repos.yaml": manifest()}, cli_checks=[("overlap", 1, "FAIL x")]
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("FAIL x", verdict.text)


class StatusTests(unittest.TestCase):
    def test_drift_on_a_repaired_field_while_it_changes_passes(self):
        verdict = fleet.judge_status(
            manifest(runner_tags=["self-hosted"]),
            manifest(runner_tags=["ubuntu-latest"]),
            payload(["runner_tags"]),
        )
        self.assertEqual(verdict.exit_status, 0, verdict.text)
        self.assertIn("verdict: pass", verdict.text)

    def test_the_repaired_field_rule_is_the_tools_not_the_wrappers(self):
        """Empty the tool's repaired-field list and the same change now fails."""
        with mock.patch.object(fleet.check_status, "REPAIRED_FIELDS", ()):
            verdict = fleet.judge_status(
                manifest(runner_tags=["self-hosted"]),
                manifest(runner_tags=["ubuntu-latest"]),
                payload(["runner_tags"]),
            )
        self.assertEqual(verdict.exit_status, 1, verdict.text)
        self.assertIn("verdict: fail", verdict.text)

    def test_drift_on_an_unchanged_declaration_passes(self):
        verdict = fleet.judge_status(manifest(), manifest(), payload(["roles"]))
        self.assertEqual(verdict.exit_status, 0, verdict.text)

    def test_a_declared_field_does_not_block_when_the_sidecar_is_passed(self):
        head = manifest(roles=["fullsend", "coder"])
        base = manifest(roles=["fullsend"])
        blocked = fleet.judge_status(head, base, payload(["roles"]))
        self.assertEqual(blocked.exit_status, 1, blocked.text)
        declared = fleet.judge_status(
            head, base, payload(["roles"]), {NAME: ["roles"]}
        )
        self.assertEqual(declared.exit_status, 0, declared.text)
        self.assertIn("declared expected", declared.text)


class PlanTests(unittest.TestCase):
    def plan(self, base, head):
        return fleet.judge_plan(
            {RELATIVE: json.loads(base)},
            {RELATIVE: json.loads(head)},
        )

    def test_the_plan_comes_from_build_plan(self):
        head = manifest("v0.57.1", tracker_repo="konflux-ci/y")
        verdict = self.plan(manifest(), head)
        body = json.loads(verdict.text)
        self.assertEqual(verdict.exit_status, 0)
        self.assertEqual(body["repositories"][0]["change"], "updated")

    def test_the_repaired_field_rule_is_the_tools_not_the_wrappers(self):
        base = manifest()
        head = manifest(tracker_repo="konflux-ci/y")
        repaired = json.loads(self.plan(base, head).text)
        self.assertTrue(repaired["repositories"][0]["repaired_only"])
        with mock.patch.object(fleet.plan_apply, "REPAIRED_FIELDS", ()):
            unchecked = json.loads(self.plan(base, head).text)
        self.assertFalse(unchecked["repositories"][0]["repaired_only"])


class DriftTests(unittest.TestCase):
    def test_a_drifted_repo_opens_an_issue(self):
        verdict = fleet.judge_drift(manifest(), payload(["roles"]), "local", [], None)
        records = json.loads(verdict.text)["records"]
        self.assertEqual(verdict.exit_status, 0)
        self.assertEqual(records[0]["action"], "open")

    def test_a_duplicate_key_in_expected_drift_stops_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "repos.yaml")
            with open(manifest_path, "w", encoding="utf-8") as handle:
                handle.write(manifest())
            sidecar = os.path.join(tmp, "expected-drift.yaml")
            with open(sidecar, "w", encoding="utf-8") as handle:
                handle.write("version: 1\nrepos: []\nrepos: []\n")
            with self.assertRaises(fleet.CannotRun):
                fleet.expected_drift_map(manifest_path)

    def test_the_title_rule_is_the_tools_not_the_wrappers(self):
        with mock.patch.object(fleet.drift_report, "TITLE_PREFIX", "changed: "):
            verdict = fleet.judge_drift(
                manifest(), payload(["roles"]), "local", [], None
            )
        self.assertEqual(
            json.loads(verdict.text)["records"][0]["title"], "changed: konflux-ci/x"
        )


class ApplyGuardTests(unittest.TestCase):
    def test_a_dirty_manifest_is_refused(self):
        verdict = fleet.judge_apply(dirty=True)
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("dirty", verdict.text)

    def test_a_clean_manifest_is_allowed(self):
        self.assertEqual(fleet.judge_apply(dirty=False).exit_status, 0)

    def test_the_install_commands_select_one_repo_when_given(self):
        dry, install = fleet.install_commands(
            "/b/fullsend", "m.yaml", "konflux-ci/x"
        )
        for command in (dry, install):
            self.assertIn("konflux-ci/x", command)

    def test_the_install_commands_never_pass_direct(self):
        dry, install = fleet.install_commands("/b/fullsend", "m.yaml")
        self.assertIn("--dry-run", dry)
        self.assertNotIn("--dry-run", install)
        for command in (dry, install):
            self.assertNotIn("--direct", command)
            self.assertIn("install", command)

    def test_a_renderer_that_records_another_revision_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            with open(os.path.join(root, "config-renderer"), "w") as handle:
                handle.write("binary\n")
            with open(
                os.path.join(root, "fullsend-source-revision"), "w"
            ) as handle:
                handle.write("abc\n")
            with open(
                os.path.join(root, "config-renderer-source-revision"), "w"
            ) as handle:
                handle.write("def\n")
            with self.assertRaises(fleet.ToolchainError):
                fleet.require_renderer_pair(root)
            with open(
                os.path.join(root, "config-renderer-source-revision"), "w"
            ) as handle:
                handle.write("abc\n")
            self.assertEqual(fleet.require_renderer_pair(root), "abc")

class Result:
    def __init__(self, code=0, out="", err=""):
        self.returncode = code
        self.stdout = out
        self.stderr = err


class LocalFixture(unittest.TestCase):
    """A private temp pin and prebuilt pinned CLI; no test reaches the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (
            fleet.BUILD_ROOT,
            fleet.ROOT,
            fleet.HACK,
            os.environ.get("FULLSEND_SRC"),
            os.environ.get("GITHUB_ENV"),
            fleet.REWRITER,
            fleet.kept_drift,
            fleet.find_tool,
            os.environ.get("GITHUB_OUTPUT"),
        )
        self.addCleanup(self.restore)
        os.environ.pop("GITHUB_ENV", None)
        os.environ.pop("GITHUB_OUTPUT", None)
        fleet.BUILD_ROOT = os.path.join(self.tmp.name, "build")
        os.makedirs(fleet.BUILD_ROOT, mode=0o700)
        fleet.find_tool = lambda name: f"/usr/bin/{name}"
        linux = mock.patch.object(
            fleet.platform, "system", return_value="Linux"
        )
        linux.start()
        self.addCleanup(linux.stop)
        self.prebuild("v0.57.1", "abc")
        fleet.ROOT = self.tmp.name
        self.repo_manifest = os.path.join(
            self.tmp.name, "manifests", "konflux-ci", "repos.yaml"
        )
        os.makedirs(os.path.dirname(self.repo_manifest))
        self.repo_text = manifest()
        with open(self.repo_manifest, "w", encoding="utf-8") as handle:
            handle.write(self.repo_text)

    def prebuild(self, pin, revision, fields=("fullsend_ref",)):
        destination = os.path.join(fleet.BUILD_ROOT, fleet.cache_key(pin))
        os.makedirs(destination, mode=0o700, exist_ok=True)
        for name in ("fullsend", "validate-manifest", "config-renderer"):
            path = os.path.join(destination, name)
            with open(path, "w", encoding="utf-8"):
                pass
            os.chmod(path, 0o755)
        facts = os.path.join(destination, "release-facts")
        with open(facts, "w", encoding="utf-8") as handle:
            handle.write(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  sandbox-image) echo "
                "'ghcr.io/fullsend-ai/fullsend-sandbox@sha256:" + "a" * 64 + "';;\n"
                "  schema-fields) " + " ".join(
                    f"echo {name};" for name in fields
                ) + ";;\n"
                "  *) exit 1;;\n"
                "esac\n"
            )
        os.chmod(facts, 0o755)
        source = os.path.join(destination, "source")
        os.makedirs(source, mode=0o700, exist_ok=True)
        for name in (
            "fullsend-source-revision",
            "config-renderer-source-revision",
        ):
            with open(
                os.path.join(destination, name),
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write(revision + "\n")

    def restore(self):
        (
            fleet.BUILD_ROOT,
            fleet.ROOT,
            fleet.HACK,
            fullsend_src,
            github_env,
            rewriter,
            drift,
            find_tool,
            github_output,
        ) = self.saved
        if fullsend_src is None:
            os.environ.pop("FULLSEND_SRC", None)
        else:
            os.environ["FULLSEND_SRC"] = fullsend_src
        if github_env is None:
            os.environ.pop("GITHUB_ENV", None)
        else:
            os.environ["GITHUB_ENV"] = github_env
        fleet.REWRITER = rewriter
        fleet.kept_drift = drift
        fleet.find_tool = find_tool
        if github_output is None:
            os.environ.pop("GITHUB_OUTPUT", None)
        else:
            os.environ["GITHUB_OUTPUT"] = github_output

    def run_fake(self, responses, calls=None, identity_seen=None):
        calls = [] if calls is None else calls

        def run(command, **kwargs):
            calls.append(list(command))
            if identity_seen is not None and not identity_seen:
                raise AssertionError("a command ran before the identity was printed")
            for key, result in responses:
                keys = key if isinstance(key, list) else [key]
                matched = all(
                    any(part in token for token in command) for part in keys
                )
                if matched:
                    return result(command) if callable(result) else result
            if command[0].endswith("release-facts"):
                return Result(0, "ghcr.io/fullsend-ai/fullsend-sandbox@sha256:"
                              + "a" * 64 + "\n")
            return Result()

        return run

    def pins_checkout(self):
        root = os.path.join(self.tmp.name, "checkout")
        fullsend = os.path.join(root, ".fullsend")
        os.makedirs(os.path.join(fullsend, "harness"))
        with open(
            os.path.join(fullsend, "config.yaml"), "w", encoding="utf-8"
        ) as handle:
            handle.write(
                "agents:\n  - name: custom\n    source: harness/custom.yaml\n"
            )
        self.harness = os.path.join(fullsend, "harness", "custom.yaml")
        with open(self.harness, "w", encoding="utf-8") as handle:
            handle.write(
                "base: https://raw.githubusercontent.com/fullsend-ai/agents/"
                + "b" * 40
                + "/harness/triage.yaml#sha256="
                + "c" * 64
                + "\n"
            )
        return root

    def fake_rewriter(self):
        path = os.path.join(self.tmp.name, "rewrite_pins.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("# fake rewriter\n")
        fleet.REWRITER = path
        return path

    def whoami(self, seen):
        def operator(run):
            seen.append("who")
            return fleet.Identity("tester"), "token"

        return operator

    def status_responses(self, status_result=None, base_text=None):
        base_text = self.repo_text if base_text is None else base_text
        responses = [] if status_result is None else [("status", status_result)]
        return responses + [
            ("merge-base", Result(0, "base-sha\n")),
            ("ls-tree", Result(0, RELATIVE + "\0")),
            ("show", Result(0, base_text)),
            ("rev-parse", Result(0, "head-sha\n")),
        ]


class AuthenticationTests(unittest.TestCase):
    def authenticate_with(self, login, out):
        return fleet.authenticate(
            None,
            lambda run: (
                fleet.identify("token", login),
                "token",
            ),
            out.write,
        )

    def test_a_forbidden_login_lookup_still_returns_the_token(self):
        def forbidden(token):
            raise fleet.IdentityUnreadable("403")

        out = io.StringIO()
        token = self.authenticate_with(forbidden, out)
        self.assertEqual(token, "token")
        self.assertEqual(
            out.getvalue(),
            "carrying on with the token; "
            "identity not readable from GET /user: 403",
        )

    def test_operator_token_still_rejects_a_missing_token(self):
        with mock.patch.dict(
            os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}
        ):
            with self.assertRaises(fleet.CannotRun) as caught:
                fleet.operator_token(lambda command, **options: Result(1))
        self.assertIn("GH_TOKEN", str(caught.exception))
        self.assertIn("GITHUB_TOKEN", str(caught.exception))

    def test_a_working_login_lookup_prints_the_login_unchanged(self):
        out = io.StringIO()
        token = self.authenticate_with(lambda token: "tester", out)
        self.assertEqual(token, "token")
        self.assertEqual(out.getvalue(), "authenticated as tester")

    def test_an_unreadable_login_never_claims_the_token_is_authenticated(self):
        def broken(token):
            raise fleet.IdentityUnreadable("401 Bad credentials")

        identity = fleet.identify("token", broken)
        self.assertTrue(
            identity.note.startswith("carrying on with the token;")
        )


class BuildCacheTests(LocalFixture):
    def test_a_world_writable_build_root_is_refused(self):
        bad = os.path.join(self.tmp.name, "shared cache")
        os.makedirs(bad)
        os.chmod(bad, 0o777)
        fleet.BUILD_ROOT = bad
        with self.assertRaises(fleet.CannotRun):
            fleet.ensure(
                "v0.57.1", "manifest.yaml", run=lambda *a, **k: Result(), out=lambda *a: None
            )

    def test_a_symlinked_build_destination_is_refused(self):
        fleet.BUILD_ROOT = os.path.join(self.tmp.name, "cache")
        os.makedirs(fleet.BUILD_ROOT, mode=0o700)
        target = os.path.join(self.tmp.name, "target")
        os.makedirs(target)
        os.symlink(target, os.path.join(fleet.BUILD_ROOT, fleet.cache_key("v0.57.1")))
        with self.assertRaises(fleet.CannotRun):
            fleet.ensure(
                "v0.57.1", "manifest.yaml", run=lambda *a, **k: Result(), out=lambda *a: None
            )

    def test_a_missing_source_checkout_triggers_a_rebuild_with_it(self):
        destination = os.path.join(
            fleet.BUILD_ROOT, fleet.cache_key("v0.57.1")
        )
        shutil.rmtree(os.path.join(destination, "source"))
        calls = []
        revision = "a" * 40

        def run(command, **kwargs):
            calls.append(list(command))
            if command[0] == "curl":
                destination = command[command.index("-o") + 1]
                with open(destination, "w") as handle:
                    if destination.endswith("checksums.txt"):
                        handle.write(
                            f"{'a' * 64}  {fleet.release_assets('v0.57.1')[0]}\n"
                        )
            elif command[0] == "tar":
                staging = command[command.index("-C") + 1]
                path = os.path.join(staging, "fullsend")
                with open(path, "w") as handle:
                    handle.write("cli\n")
                os.chmod(path, 0o755)
            elif command[0].endswith("build-fullsend.sh"):
                staging = command[-2]
                source = command[command.index("--source-checkout") + 1]
                os.makedirs(os.path.join(source, "cmd"), mode=0o700)
                validator = os.path.join(staging, "validate-manifest")
                with open(validator, "w") as handle:
                    handle.write("validator\n")
                os.chmod(validator, 0o755)
                with open(
                    os.path.join(staging, "fullsend-source-revision"), "w"
                ) as handle:
                    handle.write(revision + "\n")
                with open(
                    os.path.join(staging, "fullsend-source-ref"), "w"
                ) as handle:
                    handle.write("v0.57.1\n")
            elif command[0] == "go":
                path = command[command.index("-o") + 1]
                with open(path, "w") as handle:
                    handle.write("binary\n")
                os.chmod(path, 0o755)
            elif command[0] == "git" and "ls-remote" in command:
                return Result(
                    0,
                    f"{revision}\trefs/tags/v0.57.1\n"
                    f"{revision}\trefs/tags/v0.57.1^{{}}\n",
                )
            elif command[0] == "git" and "rev-parse" in command:
                return Result(0, revision + "\n")
            return Result()

        fleet.ensure("v0.57.1", "manifest.yaml", run=run, out=lambda *a: None)
        script = next(
            call for call in calls if call[0].endswith("build-fullsend.sh")
        )
        self.assertIn("--source-checkout", script)
        self.assertTrue(script[script.index("--source-checkout") + 1].endswith("/source"))
        self.assertTrue(os.path.isdir(os.path.join(destination, "source")))
        self.assertIn("--ref", script)
        self.assertIn("--without-cli", script)
        self.assertIn("v0.57.1", script)
        self.assertNotIn("--pin", script)

    def test_ensure_publishes_the_checkout_to_the_workflow(self):
        github_env = os.path.join(self.tmp.name, "github-env")
        with open(github_env, "w", encoding="utf-8"):
            pass
        os.environ["GITHUB_ENV"] = github_env
        build = fleet.ensure(
            "v0.57.1", "manifest.yaml", run=lambda *a, **k: Result(), out=lambda *a: None
        )
        with open(github_env, encoding="utf-8") as handle:
            self.assertIn(f"FULLSEND_SRC={build.source}\n", handle.read())

    def test_ensure_refuses_an_unwritable_workflow_environment(self):
        os.environ["GITHUB_ENV"] = self.tmp.name
        with self.assertRaises(fleet.CannotRun):
            fleet.ensure(
                "v0.57.1", "manifest.yaml", run=lambda *a, **k: Result(), out=lambda *a: None
            )

    def test_ensure_exports_the_pinned_checkout(self):
        lines = []
        build = fleet.ensure(
            "v0.57.1", "manifest.yaml", run=lambda *a, **k: Result(), out=lines.append
        )
        self.assertEqual(os.environ.get("FULLSEND_SRC"), build.source)
        self.assertEqual(build.source, os.path.join(build.destination, "source"))
        self.assertIn(f"pinned checkout: {build.source}", lines)

    def test_the_cache_key_tracks_the_local_validator_source(self):
        root = os.path.join(self.tmp.name, "hack")
        os.makedirs(os.path.join(root, "manifest-validator"))
        with open(os.path.join(root, "build-fullsend.sh"), "w") as handle:
            handle.write("build\n")
        source = os.path.join(root, "manifest-validator", "main.go")
        with open(source, "w") as handle:
            handle.write("one\n")
        first = fleet.build_inputs_digest(root)
        with open(source, "w") as handle:
            handle.write("two\n")
        self.assertNotEqual(first, fleet.build_inputs_digest(root))


class ToolchainEntryTests(LocalFixture):
    def test_toolchain_reports_and_exports_its_paths(self):
        output = os.path.join(self.tmp.name, "github-output")
        with open(output, "w", encoding="utf-8"):
            pass
        os.environ["GITHUB_OUTPUT"] = output
        lines = []
        code = fleet.cmd_toolchain(
            self.repo_manifest, run=self.run_fake([]), out=lines.append
        )
        self.assertEqual(code, 0)
        destination = os.path.join(
            fleet.BUILD_ROOT, fleet.cache_key("v0.57.1")
        )
        self.assertIn(f"toolchain: {destination}", lines)
        self.assertIn("ref: v0.57.1", lines)
        self.assertIn("commit: abc", lines)
        with open(output, encoding="utf-8") as handle:
            exported = handle.read()
        self.assertIn(f"destination={destination}\n", exported)
        self.assertIn("ref=v0.57.1\n", exported)
        self.assertIn("commit=abc\n", exported)


class EntryTests(LocalFixture):
    def test_validate_entry_runs_the_checks_and_prints_the_verdict(self):
        calls = []
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 1 manifest(s)")),
            ("validate-manifest", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [self.repo_manifest], run=self.run_fake(responses, calls)
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("verdict: pass", out.getvalue())
        flat = [" ".join(call) for call in calls]
        self.assertTrue(any("check-manifest-overlap.sh" in line for line in flat))
        self.assertTrue(any("validate-manifest" in line for line in flat))

    def test_a_failing_validator_check_fails_validate(self):
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 1")),
            ("validate-manifest", Result(1, "bad manifest")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [self.repo_manifest], run=self.run_fake(responses)
            )
        self.assertEqual(code, 1)
        self.assertIn("bad manifest", out.getvalue())

    def test_validate_reports_a_draft_that_disagrees_with_the_repository(self):
        draft = os.path.join(self.tmp.name, "drafts", "repos.yaml")
        os.makedirs(os.path.dirname(draft))
        with open(draft, "w", encoding="utf-8") as handle:
            handle.write(manifest("v0.56.1"))
        calls = []
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 2")),
            ("validate-manifest", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [draft], run=self.run_fake(responses, calls)
            )
        self.assertEqual(code, 1)
        self.assertIn("pin-agreement", out.getvalue())
        self.assertIn("v0.56.1", out.getvalue())
        self.assertIn("v0.57.1", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )

    def test_validate_reports_every_manifest_that_names_no_ref(self):
        with open(self.repo_manifest, "w", encoding="utf-8") as handle:
            handle.write("version: 1\ngithub:\n    repos: []\n")
        calls = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [self.repo_manifest], run=self.run_fake([], calls)
            )
        self.assertEqual(code, 1)
        self.assertIn("pin-agreement", out.getvalue())
        self.assertIn("github.fullsend_ref is missing", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )

    def test_validate_keeps_the_drafts_sidecar_when_the_draft_is_a_symlink(self):
        target = os.path.join(self.tmp.name, "targets", "repos.yaml")
        os.makedirs(os.path.dirname(target))
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        draft = os.path.join(self.tmp.name, "drafts", "repos.yaml")
        os.makedirs(os.path.dirname(draft))
        os.symlink(target, draft)
        with open(
            os.path.join(os.path.dirname(draft), "expected-drift.yaml"),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write("repos:\n  - name: konflux-ci/not-declared\n")
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 2")),
            ("validate-manifest", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate([draft], run=self.run_fake(responses))
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("not declared", out.getvalue())

    def test_validate_reports_a_repository_manifest_that_is_not_utf8(self):
        bad = os.path.join(
            self.tmp.name, "manifests", "konflux-ci", "bad", "repos.yaml"
        )
        os.makedirs(os.path.dirname(bad))
        with open(bad, "wb") as handle:
            handle.write(b"github:\n    fullsend_ref: \xff\n")
        with self.assertRaises(fleet.CannotRun) as caught:
            fleet.cmd_validate([self.repo_manifest], run=self.run_fake([]))
        self.assertIn(bad, str(caught.exception))

    def test_validate_overlap_covers_fleet_and_the_named_draft(self):
        fleet_manifest = os.path.join(
            self.tmp.name, "manifests", "konflux-ci", "release-team", "repos.yaml"
        )
        os.makedirs(os.path.dirname(fleet_manifest))
        with open(fleet_manifest, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        draft = os.path.join(self.tmp.name, "drafts", "repos.yaml")
        os.makedirs(os.path.dirname(draft))
        with open(draft, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        calls = []
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 3")),
            ("validate-manifest", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [draft], run=self.run_fake(responses, calls)
            )
        self.assertEqual(code, 0, out.getvalue())
        overlap = next(
            call
            for call in calls
            if any("check-manifest-overlap.sh" in part for part in call)
        )
        self.assertIn(os.path.realpath(fleet_manifest), overlap)
        self.assertIn(os.path.realpath(draft), overlap)

    def test_status_entry_prints_the_login_before_the_drift(self):
        seen = []
        responses = self.status_responses(Result(1, payload(["roles"])))
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses, [], seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue(out.getvalue().startswith("authenticated as tester"))
        self.assertIn("verdict: pass", out.getvalue())

    def test_status_reaches_the_forge_when_the_login_is_unreadable(self):
        responses = self.status_responses(Result(0, payload()))
        out = io.StringIO()

        def forbidden(token):
            raise fleet.IdentityUnreadable("403")

        with mock.patch.dict(os.environ, {"GH_TOKEN": "token"}):
            with mock.patch.object(fleet, "github_login", forbidden):
                with redirect_stdout(out):
                    code, result = fleet.live_status(
                        self.repo_manifest,
                        self.run_fake(responses),
                        fleet.operator,
                        print,
                    )
        self.assertEqual(code, fleet.EXIT_PASS, out.getvalue())
        self.assertEqual(result, payload())
        self.assertTrue(
            out.getvalue().startswith("carrying on with the token")
        )

    def test_status_uses_the_expected_drift_sidecar(self):
        with open(self.repo_manifest, "w", encoding="utf-8") as handle:
            handle.write(manifest(roles=["fullsend", "coder"]))
        with open(
            os.path.join(os.path.dirname(self.repo_manifest), "expected-drift.yaml"),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(
                "version: 1\n"
                "repos:\n"
                f"  - name: {NAME}\n"
                "    fields:\n"
                "      - field: roles\n"
                "        reason: structural\n"
            )
        responses = self.status_responses(
            Result(1, payload(["roles"])), manifest(roles=["fullsend"])
        )
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("declared expected", out.getvalue())

    def test_status_stops_without_a_merge_base(self):
        responses = [
            ("status", Result(0, payload())),
            ("merge-base", Result(1, "", "fatal: no merge base")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("origin/main", out.getvalue())

    def test_status_cannot_read_the_base_blob(self):
        responses = [
            ("status", Result(0, payload())),
            ("merge-base", Result(0, "base-sha\n")),
            ("ls-tree", Result(0, RELATIVE + "\0")),
            ("show", Result(1, "", "bad object")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("cannot read", out.getvalue())

    def test_status_treats_a_manifest_absent_from_the_base_as_new(self):
        responses = [
            ("status", Result(0, payload())),
            ("merge-base", Result(0, "base-sha\n")),
            ("ls-tree", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("new against origin/main", out.getvalue())

    def write_payload(self, body):
        path = os.path.join(self.tmp.name, "payload.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        return path

    def test_status_judges_a_saved_payload_without_querying_the_fleet(self):
        calls = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(self.status_responses(), calls),
                operator=lambda run: self.fail("the driver asked for a token"),
                payload_path=self.write_payload(payload(["roles"])),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("verdict: pass", out.getvalue())
        self.assertFalse(
            [call for call in calls if "repos" in call and "status" in call], calls
        )
        self.assertNotIn("authenticated as", out.getvalue())

    def test_status_writes_table_payload_and_both_revisions(self):
        payload_text = payload(["roles"])
        artifact = os.path.join(self.tmp.name, "status")
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(self.status_responses()),
                operator=lambda run: self.fail("the driver asked for a token"),
                payload_path=self.write_payload(payload_text),
                write=artifact,
            )
        self.assertEqual(code, 0, out.getvalue())
        table = fleet.read_text(os.path.join(artifact, "table.txt"))
        self.assertEqual(table.rstrip("\n"), out.getvalue().rstrip("\n"))
        self.assertIn("verdict: pass", table)
        self.assertEqual(
            fleet.read_text(os.path.join(artifact, "payload.json")), payload_text
        )
        revisions = json.loads(
            fleet.read_text(os.path.join(artifact, "revisions.json"))
        )
        self.assertEqual(
            revisions,
            {"manifest": RELATIVE, "base": "base-sha", "head": "head-sha"},
        )

    def test_status_writes_the_new_manifest_note_it_prints(self):
        artifact = os.path.join(self.tmp.name, "status")
        responses = [
            ("merge-base", Result(0, "base-sha\n")),
            ("ls-tree", Result(0, "")),
            ("rev-parse", Result(0, "head-sha\n")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(responses),
                operator=lambda run: self.fail("the driver asked for a token"),
                payload_path=self.write_payload(payload()),
                write=artifact,
            )
        self.assertEqual(code, 0, out.getvalue())
        table = fleet.read_text(os.path.join(artifact, "table.txt"))
        self.assertIn("new against origin/main", table)
        self.assertEqual(table.rstrip("\n"), out.getvalue().rstrip("\n"))

    def test_status_cannot_check_a_payload_that_will_not_parse(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(self.status_responses()),
                operator=lambda run: self.fail("the driver asked for a token"),
                payload_path=self.write_payload("not json\n"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("problem:", out.getvalue())
        self.assertNotIn("verdict: pass", out.getvalue())

    def test_status_cannot_check_a_missing_payload(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_status(
                self.repo_manifest,
                run=self.run_fake(self.status_responses()),
                operator=lambda run: self.fail("the driver asked for a token"),
                payload_path=os.path.join(self.tmp.name, "absent.json"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("cannot read", out.getvalue())

    def test_plan_entry_reads_both_revisions(self):
        responses = [
            ("ls-tree", Result(0, RELATIVE + "\0")),
            ("show", Result(0, manifest())),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_plan("base", "head", run=self.run_fake(responses))
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"repositories": []', out.getvalue())

    def test_plan_rejects_a_duplicate_key(self):
        responses = [
            ("ls-tree", Result(0, RELATIVE + "\0")),
            ("show", Result(0, "version: 1\nrepos: []\nrepos: []\n")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_plan("base", "head", run=self.run_fake(responses))
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("duplicate key", out.getvalue())

    def test_plan_rejects_a_revision_with_no_manifests(self):
        responses = [("ls-tree", Result(0, ""))]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_plan("base", "head", run=self.run_fake(responses))
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("holds no repos.yaml", out.getvalue())

    def test_plan_preserves_a_path_containing_spaces(self):
        spaced = "manifests/my team/repos.yaml"
        responses = [
            ("ls-tree", Result(0, spaced + "\0")),
            ("show", Result(0, manifest())),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_plan("base", "head", run=self.run_fake(responses))
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"repositories": []', out.getvalue())

    def test_drift_entry_opens_an_issue_from_a_drifting_status(self):
        issues = os.path.join(self.tmp.name, "issues.json")
        with open(issues, "w", encoding="utf-8") as handle:
            handle.write("[]")
        seen = []
        responses = [("status", Result(1, payload(["roles"])))]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_drift(
                self.repo_manifest,
                issues,
                run=self.run_fake(responses, [], seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"action": "open"', out.getvalue())


class LocalAgentsTests(unittest.TestCase):
    """local_agents mirrors AgentEntry.DerivedName: the source names the agent."""

    def test_a_source_without_a_name_derives_the_basename(self):
        mapping = fleet.local_agents(
            "agents:\n  - source: harness/review.yaml\n"
        )
        self.assertEqual(mapping, {"harness/review.yaml": "review"})

    def test_a_source_fragment_is_not_part_of_the_derived_name(self):
        source = "harness/review.yaml#sha256=" + "a" * 64
        mapping = fleet.local_agents(f"agents:\n  - source: {source}\n")
        self.assertEqual(mapping, {source: "review"})

    def test_a_present_name_wins_over_the_source(self):
        mapping = fleet.local_agents(
            "agents:\n  - name: custom\n    source: harness/other.yaml\n"
        )
        self.assertEqual(mapping, {"harness/other.yaml": "custom"})

    def test_an_entry_with_neither_name_nor_source_is_skipped(self):
        mapping = fleet.local_agents("agents:\n  - trigger: event.x\n")
        self.assertEqual(mapping, {})


class PinsTests(LocalFixture):
    def test_pins_refuses_while_the_rewriter_is_absent(self):
        fleet.REWRITER = os.path.join(self.tmp.name, "missing.py")
        calls = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest,
                NAME,
                self.pins_checkout(),
                run=self.run_fake([], calls),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("KFLUXDP-1482", out.getvalue())
        self.assertEqual(calls, [])

    def test_pins_updates_harnesses_then_calls_the_rewriter(self):
        rewriter = self.fake_rewriter()
        checkout = self.pins_checkout()
        agents_sha = "d" * 40
        calls = []
        harness = self.harness

        def update(command):
            with open(harness, "w", encoding="utf-8") as handle:
                handle.write(
                    "base: https://raw.githubusercontent.com/fullsend-ai/"
                    "agents/"
                    + agents_sha
                    + "/harness/triage.yaml#sha256="
                    + "e" * 64
                    + "\n"
                )
            return Result(0, "Updated agent custom\n")

        responses = [
            ("ls-remote", Result(0, f"{agents_sha}\trefs/tags/v0.57.1\n")),
            (["agent", "update"], update),
            (rewriter, Result(0, "--- a/workflow\n+++ b/workflow\n")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest,
                NAME,
                checkout,
                run=self.run_fake(responses, calls),
            )
        self.assertEqual(code, 1, out.getvalue())
        agent_call = next(
            call for call in calls if "agent" in call and "update" in call
        )
        self.assertIn(agents_sha, agent_call)
        self.assertIn("--fullsend-dir", agent_call)
        rewriter_call = next(
            call
            for call in calls
            if any(rewriter in part for part in call)
        )
        self.assertIn("--tag", rewriter_call)
        self.assertIn("v0.57.1", rewriter_call)
        self.assertIn("--commit", rewriter_call)
        self.assertIn("--sandbox-image", rewriter_call)
        self.assertTrue(
            any(
                part.endswith("@sha256:" + "a" * 64)
                for part in rewriter_call
            )
        )
        self.assertIn("agent update diff:", out.getvalue())
        self.assertIn(agents_sha, out.getvalue())
        self.assertIn("--- a/.fullsend/harness/custom.yaml", out.getvalue())
        self.assertIn("+++ b/.fullsend/harness/custom.yaml", out.getvalue())
        self.assertIn("rewriter diff:", out.getvalue())
        self.assertIn("+++ b/workflow", out.getvalue())

    def test_pins_without_harnesses_still_calls_the_rewriter(self):
        rewriter = self.fake_rewriter()
        checkout = os.path.join(self.tmp.name, "empty")
        os.makedirs(checkout)
        agents_sha = "d" * 40
        calls = []
        responses = [
            ("ls-remote", Result(0, f"{agents_sha}\trefs/tags/v0.57.1\n")),
            (rewriter, Result(0, "rewriter diff\n")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest,
                NAME,
                checkout,
                run=self.run_fake(responses, calls),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertFalse(
            any("agent" in call and "update" in call for call in calls)
        )
        self.assertIn("no harness base", out.getvalue())
        self.assertIn("rewriter diff", out.getvalue())

    def test_pins_treats_rewriter_exit_one_as_changed(self):
        rewriter = self.fake_rewriter()
        checkout = os.path.join(self.tmp.name, "empty")
        os.makedirs(checkout)
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest,
                NAME,
                checkout,
                run=self.run_fake([(rewriter, Result(1, "rewriter diff"))]),
            )
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("checkout updated", out.getvalue())

    def test_pins_delegates_manifest_membership_to_check_status(self):
        self.fake_rewriter()
        with mock.patch.object(
            fleet.check_status, "match_entry", return_value=None
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                code = fleet.cmd_pins(
                    self.repo_manifest,
                    NAME,
                    self.pins_checkout(),
                    run=self.run_fake([]),
                )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("not declared", out.getvalue())

    def test_pins_refuses_a_harness_with_no_registered_agent(self):
        self.fake_rewriter()
        checkout = self.pins_checkout()
        with open(
            os.path.join(checkout, ".fullsend", "config.yaml"),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write("version: '1'\n")
        calls = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest,
                NAME,
                checkout,
                run=self.run_fake(
                    [("ls-remote", Result(0, f"{'d' * 40}\trefs/tags/v0.57.1\n"))],
                    calls,
                ),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("no agent", out.getvalue())
        self.assertFalse(
            any("agent" in call and "update" in call for call in calls)
        )

    def test_parse_tag_prefers_the_peeled_commit(self):
        tag_object = "a" * 40
        commit = "b" * 40
        remote = (
            f"{tag_object}\trefs/tags/v1\n"
            f"{commit}\trefs/tags/v1^{{}}\n"
        )
        self.assertEqual(fleet.parse_tag(remote, "v1"), commit)

    def test_a_tag_only_sandbox_image_is_refused_before_any_update(self):
        self.fake_rewriter()
        checkout = os.path.join(self.tmp.name, "empty")
        os.makedirs(checkout)
        calls = []
        run = self.run_fake([], calls)

        def tag_only(command, **kwargs):
            if command[0].endswith("release-facts"):
                calls.append(list(command))
                return Result(
                    0, "ghcr.io/fullsend-ai/fullsend-sandbox:latest\n"
                )
            return run(command, **kwargs)

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_pins(
                self.repo_manifest, NAME, checkout, run=tag_only
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("digest-pinned", out.getvalue())
        self.assertFalse(
            any("agent" in call and "update" in call for call in calls)
        )


class ConvergeTests(LocalFixture):
    def manifest_file(self):
        path = os.path.join(self.tmp.name, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        return path

    def ready(self, calls, decision=None):
        rewriter = self.fake_rewriter()
        original = fleet.keep_drift.require_renderer
        self.addCleanup(
            setattr, fleet.keep_drift, "require_renderer", original
        )
        renderer_dir = os.path.join(self.tmp.name, "verified-renderer")
        os.makedirs(renderer_dir, exist_ok=True)
        with open(
            os.path.join(renderer_dir, "fullsend-source-revision"), "w",
            encoding="utf-8",
        ) as handle:
            handle.write("abc\n")
        fleet.keep_drift.require_renderer = (
            lambda manifest, **kwargs: renderer_dir
        )
        original = fleet.keep_drift.require_targets
        self.addCleanup(setattr, fleet.keep_drift, "require_targets", original)
        fleet.keep_drift.require_targets = (
            lambda manifest, repo, checkout, run, out, **kwargs: None
        )
        original = fleet.keep_drift.require_checkout
        self.addCleanup(setattr, fleet.keep_drift, "require_checkout", original)
        fleet.keep_drift.require_checkout = lambda checkout, repo, run: None
        decision = decision or fleet.Decision(
            fleet.DECISION_CLOSE, "nothing-to-deliver"
        )

        def drift(manifest, repo, checkout, run=..., out=..., **kwargs):
            calls.append("decision")
            return decision

        fleet.kept_drift = drift
        return rewriter

    def test_converge_refuses_until_the_pin_rewriter_lands(self):
        fleet.REWRITER = os.path.join(self.tmp.name, "missing.py")
        calls = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                self.repo_manifest,
                NAME,
                self.pins_checkout(),
                run=self.run_fake([], calls),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("KFLUXDP-1482", out.getvalue())
        self.assertNotIn("KFLUXDP-1479", out.getvalue())
        self.assertEqual(calls, [])

    def test_converge_refuses_a_policy_target_the_render_lacks(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        out = io.StringIO()
        with mock.patch.object(
            fleet.keep_drift,
            "require_targets",
            side_effect=fleet.keep_drift.CannotKeep(
                "shim-policy names the poller, which the render lacks"
            ),
        ):
            with redirect_stdout(out):
                code = fleet.cmd_converge(
                    manifest_path,
                    NAME,
                    self.pins_checkout(),
                    run=self.run_fake(
                        [
                            ("ls-files", Result(0, "repos.yaml\n")),
                            ("status", Result(0, "")),
                        ],
                        calls,
                    ),
                )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("reason=renderer-missing", out.getvalue())
        self.assertFalse(any("install" in " ".join(call) for call in calls))

    def test_converge_refuses_a_dirty_manifest_before_building(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, " M repos.yaml\n")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
            )
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("reason=manifest-refused", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )
        self.assertFalse(any("install" in " ".join(call) for call in calls))

    def test_converge_refuses_before_install_when_the_checkout_is_wrong(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        out = io.StringIO()
        with mock.patch.object(
            fleet.keep_drift,
            "require_checkout",
            side_effect=fleet.keep_drift.CannotKeep("origin names another repo"),
        ):
            with redirect_stdout(out):
                code = fleet.cmd_converge(
                    manifest_path,
                    NAME,
                    self.pins_checkout(),
                    run=self.run_fake([], calls),
                )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("reason=checkout-mismatch", out.getvalue())
        self.assertEqual(calls, [])

    def test_converge_refuses_before_install_when_the_renderer_is_missing(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        out = io.StringIO()
        with mock.patch.object(
            fleet.keep_drift,
            "require_renderer",
            side_effect=fleet.keep_drift.CannotKeep("no renderer build"),
        ):
            with redirect_stdout(out):
                code = fleet.cmd_converge(
                    manifest_path,
                    NAME,
                    self.pins_checkout(),
                    run=self.run_fake([], calls),
                )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("reason=renderer-missing", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )

    def test_converge_orders_install_pins_and_the_decision(self):
        manifest_path = self.manifest_file()
        checkout = self.pins_checkout()
        calls = []
        rewriter = self.ready(calls)
        agents_sha = "d" * 40
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
            (["repos", "install", "-f"], Result(0, "opened a pull request")),
            ("diff", Result(0, "--- a/repos.yaml\n")),
            ("ls-remote", Result(0, f"{agents_sha}\trefs/tags/v0.57.1\n")),
            (["agent", "update"], Result(0, "Updated agent custom")),
            (rewriter, Result(0, "rewriter diff")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                checkout,
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        flat = [" ".join(call) if isinstance(call, list) else call for call in calls]
        dry_run = next(index for index, c in enumerate(flat) if "--dry-run" in c)
        real_install = next(
            index
            for index, c in enumerate(flat)
            if "install" in c and "--dry-run" not in c
        )
        agent = next(index for index, c in enumerate(flat) if "agent update" in c)
        rewritten = next(index for index, c in enumerate(flat) if "rewrite_pins" in c)
        decision = flat.index("decision")
        self.assertLess(dry_run, real_install)
        self.assertLess(real_install, agent)
        self.assertLess(agent, rewritten)
        self.assertLess(rewritten, decision)
        agent_call = calls[agent]
        expected = os.path.join(
            fleet.BUILD_ROOT, fleet.cache_key("v0.57.1"), "fullsend"
        )
        self.assertEqual(agent_call[0], expected)
        self.assertEqual(calls[dry_run][0], expected)
        self.assertEqual(calls[real_install][0], expected)
        self.assertIn(NAME, calls[real_install])
        self.assertIn(
            f"converge: repo={NAME} decision=close reason=nothing-to-deliver",
            out.getvalue(),
        )
        self.assertIn("next: close the pull request", out.getvalue())
        self.assertFalse(
            any(
                c.startswith("git") and ("commit" in c or "push" in c)
                for c in flat
            )
        )

    def test_converge_reports_leave_open_when_a_step_cannot_start(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)

        def no_token(run):
            raise fleet.CannotRun("no GitHub token")

        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
                operator=no_token,
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn(
            f"converge: repo={NAME} decision=leave-open reason=install-failed",
            out.getvalue(),
        )
        self.assertFalse(any("install" in " ".join(call) for call in calls))

    def test_converge_reports_leave_open_when_install_fails(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, " M repos.yaml")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("reason=manifest-refused", out.getvalue())
        self.assertFalse(any("install" in " ".join(call) for call in calls))
        self.assertFalse(
            any("agent update" in " ".join(call) for call in calls)
        )

    def test_converge_reports_leave_open_when_pins_fail(self):
        manifest_path = self.manifest_file()
        calls = []
        rewriter = self.ready(calls)
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
            (["repos", "install", "-f"], Result(0, "opened a pull request")),
            ("diff", Result(0, "--- a/repos.yaml\n")),
            ("ls-remote", Result(0, f"{'d' * 40}\trefs/tags/v0.57.1\n")),
            (["agent", "update"], Result(0, "Updated agent custom")),
            (rewriter, Result(2, "", "cannot check")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn(
            f"converge: repo={NAME} decision=leave-open reason=pins-failed",
            out.getvalue(),
        )

    def test_converge_keeps_the_decision_line_parseable(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(
            calls,
            fleet.Decision(fleet.DECISION_CLOSE, "two words"),
        )
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
            (["repos", "install", "-f"], Result(0, "opened a pull request")),
            ("diff", Result(0, "--- a/repos.yaml\n")),
            ("ls-remote", Result(0, f"{'d' * 40}\trefs/tags/v0.57.1\n")),
            (["agent", "update"], Result(0, "Updated agent custom")),
            (fleet.REWRITER, Result(0, "rewriter diff")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(
            f"converge: repo={NAME} decision=close reason=unreported",
            out.getvalue(),
        )

    def test_converge_dry_run_stops_before_pins(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(calls)
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                dry_run=True,
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        flat = [" ".join(call) for call in calls]
        self.assertTrue(any("--dry-run" in c for c in flat))
        self.assertFalse(any("agent update" in c for c in flat))
        self.assertFalse(any("rewrite_pins" in c for c in flat))
        self.assertNotIn("decision", calls)
        self.assertIn("decision=pending reason=dry-run", out.getvalue())

    def test_converge_reports_leave_open_when_differences_remain(self):
        manifest_path = self.manifest_file()
        calls = []
        self.ready(
            calls,
            fleet.Decision(fleet.DECISION_OPEN, "kept-differences"),
        )
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
            (["repos", "install", "-f"], Result(0, "opened a pull request")),
            ("diff", Result(0, "--- a/repos.yaml\n")),
            ("ls-remote", Result(0, f"{'d' * 40}\trefs/tags/v0.57.1\n")),
            (["agent", "update"], Result(0, "Updated agent custom")),
            (fleet.REWRITER, Result(0, "rewriter diff")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_converge(
                manifest_path,
                NAME,
                self.pins_checkout(),
                run=self.run_fake(responses, calls),
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(
            f"converge: repo={NAME} decision=leave-open "
            "reason=kept-differences",
            out.getvalue(),
        )
        self.assertIn(
            "next: commit the branch, then merge the pull request",
            out.getvalue(),
        )


class BumpMaterialTests(unittest.TestCase):
    def test_tags_in_range_are_oldest_first(self):
        tags = ["v0.57.1", "v0.58.0", "v0.58.1", "v0.59.0-rc1"]
        self.assertEqual(
            fleet.tags_in_range(tags, "v0.57.1", "v0.58.1"),
            ["v0.58.0", "v0.58.1"],
        )

    def test_prereleases_sort_before_the_release(self):
        tags = ["v0.57.1", "v0.58.0-rc1", "v0.58.0"]
        self.assertEqual(
            fleet.tags_in_range(tags, "v0.57.1", "v0.58.0"),
            ["v0.58.0-rc1", "v0.58.0"],
        )

    def test_breaking_subjects_are_filtered(self):
        commits = [
            {"sha": "a" * 40, "commit": {"message": "feat!: drop a key\n"}},
            {"sha": "b" * 40, "commit": {"message": "fix: typo\n"}},
            {
                "sha": "c" * 40,
                "commit": {"message": "refactor(config)!: rename\n"},
            },
        ]
        self.assertEqual(
            fleet.breaking_subjects(commits),
            [
                ("a" * 12, "feat!: drop a key"),
                ("c" * 12, "refactor(config)!: rename"),
            ],
        )

    def test_agents_tag_is_read_from_the_release_body(self):
        body = "See fullsend-ai/agents/releases/tag/v0.58.0 for the agents."
        self.assertEqual(fleet.agents_tag_from_body(body), "v0.58.0")
        self.assertIsNone(fleet.agents_tag_from_body("no link"))


class BumpReviewTests(LocalFixture):
    def setUp(self):
        super().setUp()
        self.prebuild("v0.57.1", "abc", fields=("fullsend_ref", "old_field"))
        self.prebuild("v0.58.0", "d" * 40, fields=("fullsend_ref", "new_field"))

    def fetch_json(self, url, token):
        if "agents/releases" in url:
            return {"body": "agents notes"}
        if "fullsend/releases" in url:
            return {"body": "notes\nfullsend-ai/agents@v0.58.0"}
        if "compare" in url:
            return {
                "commits": [
                    {
                        "sha": "a" * 40,
                        "commit": {"message": "feat!: drop old key\n\nbody"},
                    }
                ]
            }
        raise AssertionError(url)

    def run_fake(self, calls, tag_revision="d" * 40):
        def run(command, **kwargs):
            calls.append(list(command))
            joined = " ".join(command)
            if "diff" in command and "--name-only" in command:
                return Result(0, "manifests/konflux-ci/repos.yaml\n")
            if "main:manifests/" in joined:
                return Result(0, manifest("v0.57.1"))
            if "bump:manifests/" in joined:
                return Result(0, manifest("v0.58.0"))
            if "refs/tags/v0.58.0" in joined:
                return Result(0, f"{tag_revision}\trefs/tags/v0.58.0\n")
            if "ls-remote" in command:
                return Result(
                    0,
                    "x\trefs/tags/v0.57.1\nx\trefs/tags/v0.58.0\n",
                )
            if "diff" in command:
                return Result(0, "diff --git a/manifests/x b/manifests/x\n")
            if "ls-tree" in command:
                return Result(0, "manifests/konflux-ci/repos.yaml\0")
            if "--dry-run" in command:
                return Result(0, "dry run output")
            if command[0].endswith("release-facts"):
                if "/v0.58.0-" in command[0]:
                    return Result(0, "fullsend_ref\nnew_field\n")
                return Result(0, "fullsend_ref\nold_field\n")
            return Result()

        return run

    def review(self, calls, tag_revision="d" * 40):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "main",
                "bump",
                run=self.run_fake(calls, tag_revision),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=self.fetch_json,
            )
        return code, out.getvalue()

    def test_bump_review_gathers_all_material(self):
        code, text = self.review([])
        self.assertEqual(code, 0, text)
        for needle in (
            "Bump review material: main (v0.57.1) -> bump (v0.58.0)",
            "staleness: fresh",
            "dry run output",
            "### v0.58.0",
            "notes",
            "### fullsend-ai/agents v0.58.0",
            "agents notes",
            "diff --git",
            "added: new_field",
            "removed: old_field",
            "feat!: drop old key",
        ):
            self.assertIn(needle, text)

    def test_bump_review_survives_a_manifest_added_at_head(self):
        base = self.run_fake([])

        def run(command, **kwargs):
            joined = " ".join(command)
            if "diff" in command and "--name-only" in command:
                return Result(0, "manifests/konflux-ci/new/repos.yaml\n")
            if "main:manifests/konflux-ci/new/repos.yaml" in joined:
                return Result(1, "", "missing")
            return base(command, **kwargs)

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "main",
                "bump",
                run=run,
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=self.fetch_json,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(
            "Bump review material: main (v0.57.1) -> bump (v0.58.0)",
            out.getvalue(),
        )

    def test_a_release_tag_is_explained_not_echoed(self):
        def run(command, **kwargs):
            if "diff" in command:
                return Result(128, "", "fatal: bad revision 'v0.57.1'")
            return Result()

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "v0.57.1",
                "v0.59.0",
                run=run,
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=lambda url, token: None,
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("bad revision", out.getvalue())
        self.assertIn("release tags are not revisions here", out.getvalue())

    def test_a_release_that_cannot_report_its_fields_stops_the_material(self):
        base = self.run_fake([])

        def run(command, **kwargs):
            if command[0].endswith("release-facts") and "/v0.58.0-" in command[0]:
                return Result(1, "", "the manifest structs would not load")
            return base(command, **kwargs)

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "main",
                "bump",
                run=run,
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=self.fetch_json,
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("cannot read schema-fields", out.getvalue())

    def test_a_missing_agents_link_is_reported_not_guessed(self):
        def fetch_json(url, token):
            if "agents/releases" in url:
                raise AssertionError("agents release must not be guessed")
            if "fullsend/releases" in url:
                return {"body": "notes without an agents link"}
            return self.fetch_json(url, token)

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "main",
                "bump",
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=fetch_json,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("### fullsend-ai/agents (no link)", out.getvalue())

    def test_a_missing_compare_stops_the_material(self):
        def fetch_json(url, token):
            if "compare" in url:
                return None
            return self.fetch_json(url, token)

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_bump_review(
                "main",
                "bump",
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                get_json=fetch_json,
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("cannot compare", out.getvalue())

    def test_bump_review_flags_a_stale_dry_run(self):
        self.prebuild("v0.58.0", "e" * 40)
        code, text = self.review([], tag_revision="d" * 40)
        self.assertEqual(code, 0, text)
        self.assertIn("STALE", text)
        self.assertIn("built from " + "e" * 40, text)


class ApplyEntryTests(LocalFixture):
    def manifest_file(self):
        path = os.path.join(self.tmp.name, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        return path

    def responses(self, status_result):
        return [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", status_result),
            ("--dry-run", Result(0, "would update")),
            (["repos", "install", "-f"], Result(0, "opened a pull request")),
            ("diff", Result(0, "--- a/repos.yaml\n+++ b/repos.yaml\n")),
        ]

    def test_apply_dry_runs_then_installs_and_prints_the_manifest_diff(self):
        manifest_path = self.manifest_file()
        calls = []
        seen = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(self.responses(Result(0, "")), calls, seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue(out.getvalue().startswith("authenticated as tester"))
        flat = [" ".join(call) for call in calls]
        dry_run = next(index for index, call in enumerate(flat) if "--dry-run" in call)
        install = next(
            index
            for index, call in enumerate(flat)
            if "install" in call and "--dry-run" not in call
        )
        self.assertLess(dry_run, install)
        self.assertIn("git -C", flat[-1])
        self.assertIn("diff", flat[-1])
        self.assertIn("+++ b/repos.yaml", out.getvalue())
        self.assertIn("pins", out.getvalue())
        self.assertFalse(any("--direct" in call for call in calls))

    def test_apply_refuses_a_dirty_manifest_before_installing(self):
        manifest_path = self.manifest_file()
        calls = []
        seen = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(
                    self.responses(Result(0, " M repos.yaml")), calls, seen
                ),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 1)
        self.assertIn("dirty", out.getvalue())
        self.assertFalse(any("install" in call for call in calls))

    def test_apply_refuses_a_manifest_without_a_ref_before_building(self):
        manifest_path = os.path.join(self.tmp.name, "repos.yaml")
        with open(manifest_path, "w", encoding="utf-8") as handle:
            handle.write("version: 1\ngithub:\n    repos: []\n")
        calls = []
        seen = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake([], calls, seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("fullsend_ref", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )

    def test_apply_refuses_a_dirty_ref_change_before_building(self):
        manifest_path = self.manifest_file()
        with open(manifest_path, "w", encoding="utf-8") as handle:
            handle.write(manifest("v0.56.1"))
        calls = []
        seen = []
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(
                    self.responses(Result(0, " M repos.yaml")), calls, seen
                ),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("dirty", out.getvalue())
        self.assertFalse(
            any("build-fullsend.sh" in " ".join(call) for call in calls)
        )

    def test_apply_refuses_a_manifest_outside_the_checkout(self):
        calls = []
        seen = []
        with tempfile.TemporaryDirectory() as other:
            outside = os.path.join(other, "repos.yaml")
            with open(outside, "w", encoding="utf-8") as handle:
                handle.write(manifest())
            out = io.StringIO()
            with redirect_stdout(out):
                code = fleet.cmd_apply(
                    outside,
                    run=self.run_fake([], calls, seen),
                    operator=self.whoami(seen),
                )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("outside", out.getvalue())
        self.assertFalse(any("install" in call for call in calls))

    def test_apply_refuses_an_untracked_manifest(self):
        manifest_path = self.manifest_file()
        calls = []
        seen = []
        responses = [
            ("ls-files", Result(1, "", "error: pathspec did not match")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(responses, calls, seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("not a tracked file", out.getvalue())
        self.assertFalse(any("install" in call for call in calls))

    def test_apply_refuses_when_git_cannot_inspect_the_manifest(self):
        manifest_path = self.manifest_file()
        calls = []
        seen = []
        responses = [
            ("ls-files", Result(0, "repos.yaml\n")),
            ("status", Result(128, "", "fatal: not a git repository")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(responses, calls, seen),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("cannot inspect", out.getvalue())
        self.assertFalse(any("install" in call for call in calls))

    def test_apply_rechecks_the_manifest_before_the_real_install(self):
        manifest_path = self.manifest_file()
        calls = []
        statuses = iter(["", " M repos.yaml"])

        def run(command, **kwargs):
            calls.append(list(command))
            joined = " ".join(command)
            if "ls-files" in joined:
                return Result(0, "repos.yaml\n")
            if "status" in command:
                return Result(0, next(statuses))
            if "--dry-run" in command:
                return Result(0, "would update")
            if "install" in command:
                return Result(0, "opened a pull request")
            return Result()

        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=run,
                operator=lambda run: (fleet.Identity("tester"), "token"),
            )
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("changed during the dry run", out.getvalue())
        installs = [call for call in calls if "install" in call]
        self.assertEqual(len(installs), 1)
        self.assertIn("--dry-run", installs[0])

    def test_the_apply_entry_point_refuses_direct(self):
        manifest_path = self.manifest_file()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            fleet.main(["apply", manifest_path, "--direct"])
        self.assertEqual(caught.exception.code, 2)


class KeptDriftTests(unittest.TestCase):
    def test_the_driver_uses_the_modules_decision(self):
        with mock.patch.object(
            fleet.keep_drift,
            "keep_drift",
            return_value=("close", "nothing-to-deliver"),
        ) as module:
            decision = fleet.kept_drift("m.yaml", NAME, "/tmp/x")
        self.assertEqual(
            decision, fleet.Decision(fleet.DECISION_CLOSE, "nothing-to-deliver")
        )
        module.assert_called_once()


class FixupTests(LocalFixture):
    def manifest_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        return path

    def test_fixup_reports_the_kept_drift_verdict(self):
        out = io.StringIO()
        with mock.patch.object(
            fleet.keep_drift,
            "keep_drift",
            return_value=("leave-open", "kept-differences"),
        ):
            code = fleet.cmd_fixup(
                self.manifest_file(), NAME, "/tmp/x", out=out.write
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn(
            f"fixup: repo={NAME} decision=leave-open reason=kept-differences",
            out.getvalue(),
        )

    def test_fixup_cannot_check_an_unmappable_policy(self):
        out = io.StringIO()
        with mock.patch.object(
            fleet.keep_drift,
            "keep_drift",
            side_effect=fleet.keep_drift.CannotKeep("cannot map event"),
        ):
            code = fleet.cmd_fixup(
                self.manifest_file(), NAME, "/tmp/x", out=out.write
            )
        self.assertEqual(code, 2)
        self.assertIn("cannot map event", out.getvalue())




PINNED_MANIFEST = """\
# Fleet manifest for one team.
# Every repository below is rendered from the pin, never from a local build.
version: 1
github:
    # The release every managed file in these repositories comes from.
    mint_url: https://mint.fullsend.sh
    fullsend_ref: v0.57.1  # moved only by the bump review
    repos:
        - name: konflux-ci/x
"""


class PinVariantTests(unittest.TestCase):
    def test_a_variant_changes_only_the_ref_value(self):
        variant = fleet._pin_variant_text(PINNED_MANIFEST, "v0.58.0")
        before = PINNED_MANIFEST.splitlines()
        after = variant.splitlines()
        self.assertEqual(len(before), len(after))
        self.assertEqual(
            [(old, new) for old, new in zip(before, after) if old != new],
            [
                (
                    "    fullsend_ref: v0.57.1  "
                    "# moved only by the bump review",
                    "    fullsend_ref: v0.58.0  "
                    "# moved only by the bump review",
                )
            ],
        )

    def test_a_flow_style_manifest_keeps_every_other_value(self):
        text = manifest()
        variant = fleet._pin_variant_text(text, "v0.58.0")
        self.assertEqual(variant, text.replace('"v0.57.1"', '"v0.58.0"'))

    def test_a_manifest_without_a_github_mapping_is_refused(self):
        with self.assertRaises(ValueError):
            fleet._pin_variant_text("version: 1\n", "v0.58.0")

    def test_a_pin_that_cannot_be_spliced_is_refused(self):
        anchored = (
            "version: 1\n"
            "github:\n"
            "    fullsend_ref: &pin v0.57.1\n"
            "    mirror: *pin\n"
        )
        with self.assertRaises(ValueError):
            fleet._pin_variant_text(anchored, "v0.58.0")


class PinVariantFileTests(unittest.TestCase):
    def test_the_file_the_probe_reads_differs_by_exactly_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "repos.yaml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(PINNED_MANIFEST)
            variant, directory = fleet._pin_variant(path, "v0.58.0")
            try:
                with open(variant, encoding="utf-8") as handle:
                    text = handle.read()
            finally:
                shutil.rmtree(directory, ignore_errors=True)
        self.assertEqual(
            text, PINNED_MANIFEST.replace("v0.57.1", "v0.58.0")
        )


class PreviewTests(LocalFixture):
    @contextlib.contextmanager
    def fake_clone(self, repo, run, token):
        yield self.tmp.name

    def test_preview_tree_never_runs_install(self):
        calls = []
        with mock.patch.object(
            fleet.keep_drift, "render_managed", return_value=({}, [])
        ), mock.patch.object(
            fleet.keep_drift, "write_updates", return_value=[]
        ), mock.patch.object(
            fleet, "cmd_pins", return_value=0
        ), mock.patch.object(
            fleet,
            "kept_drift",
            return_value=fleet.Decision(
                fleet.DECISION_CLOSE, "nothing-to-deliver"
            ),
        ), mock.patch.object(
            fleet, "cmd_apply", side_effect=AssertionError("a real install ran")
        ), mock.patch.object(
            fleet,
            "install_commands",
            side_effect=AssertionError("a real install was built"),
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([], calls),
            )
        self.assertTrue(result.ok, result.error)
        flat = [" ".join(call) for call in calls]
        self.assertFalse(any("repos install" in call for call in flat))

    def test_a_toolchain_failure_is_a_gap_not_a_break(self):
        with mock.patch.object(
            fleet, "ensure", side_effect=fleet.ToolchainError("no toolchain")
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertFalse(result.checked)
        verdict = fleet.review.classify(
            fleet.review.AXIS_CONFIG,
            fleet.review.RenderSet(True, True, {}),
            fleet.review.RenderSet(
                result.parsed,
                result.ok,
                result.files,
                result.error,
                checked=result.checked,
            ),
        )
        self.assertEqual(verdict.verdict, fleet.review.VERDICT_CANNOT_CHECK)

    def test_preview_prints_the_diff_and_returns_changed(self):
        preview = fleet.Preview(
            True,
            True,
            "kept-differences",
            "diff --git a/x b/x\n",
            "",
            {},
            (),
        )
        out = io.StringIO()
        with mock.patch.object(
            fleet, "_clone_checkout", self.fake_clone
        ), mock.patch.object(fleet, "preview_tree", return_value=preview):
            code = fleet.cmd_preview(
                self.repo_manifest,
                NAME,
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                out=out.write,
            )
        self.assertEqual(code, 1)
        self.assertIn("diff --git a/x b/x", out.getvalue())
        self.assertIn(
            f"preview: repo={NAME} decision=diff-to-deliver", out.getvalue()
        )

    def test_preview_nothing_to_deliver_returns_pass(self):
        preview = fleet.Preview(
            True, True, "nothing-to-deliver", "", "", {}, ()
        )
        out = io.StringIO()
        with mock.patch.object(
            fleet, "_clone_checkout", self.fake_clone
        ), mock.patch.object(fleet, "preview_tree", return_value=preview):
            code = fleet.cmd_preview(
                self.repo_manifest,
                NAME,
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                out=out.write,
            )
        self.assertEqual(code, 0)
        self.assertIn("decision=nothing-to-deliver", out.getvalue())

    def test_preview_could_not_check_returns_two(self):
        preview = fleet.Preview(
            False, True, "", "", "renderer missing", {}, ()
        )
        out = io.StringIO()
        with mock.patch.object(
            fleet, "_clone_checkout", self.fake_clone
        ), mock.patch.object(fleet, "preview_tree", return_value=preview):
            code = fleet.cmd_preview(
                self.repo_manifest,
                NAME,
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                out=out.write,
            )
        self.assertEqual(code, 2)
        self.assertIn("problem: renderer missing", out.getvalue())

    def test_preview_write_stages_the_deliverable(self):
        preview = fleet.Preview(
            True,
            True,
            "kept-differences",
            "diff\n",
            "",
            {".fullsend/config.yaml": "version: '1'\n"},
            (),
        )
        target = os.path.join(self.tmp.name, "written")
        out = io.StringIO()
        with mock.patch.object(
            fleet, "_clone_checkout", self.fake_clone
        ), mock.patch.object(fleet, "preview_tree", return_value=preview):
            code = fleet.cmd_preview(
                self.repo_manifest,
                NAME,
                write=target,
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                out=out.write,
            )
        self.assertEqual(code, 1)
        with open(
            os.path.join(target, ".fullsend", "config.yaml"), encoding="utf-8"
        ) as handle:
            self.assertEqual(handle.read(), "version: '1'\n")

    def test_a_pins_failure_is_a_gap_not_a_break(self):
        with mock.patch.object(
            fleet.keep_drift, "render_managed", return_value=({}, [])
        ), mock.patch.object(
            fleet.keep_drift, "write_updates", return_value=[]
        ), mock.patch.object(fleet, "cmd_pins", return_value=2):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertTrue(result.parsed)
        self.assertFalse(result.ok)
        self.assertFalse(result.checked)
        verdict = fleet.review.classify(
            fleet.review.AXIS_CONFIG,
            fleet.review.RenderSet(True, True, {}),
            fleet.review.RenderSet(
                result.parsed,
                result.ok,
                result.files,
                result.error,
                checked=result.checked,
            ),
        )
        self.assertEqual(verdict.verdict, fleet.review.VERDICT_CANNOT_CHECK)

    def test_a_git_staging_failure_is_a_gap_not_a_break(self):
        with mock.patch.object(
            fleet.keep_drift, "render_managed", return_value=({}, [])
        ), mock.patch.object(
            fleet.keep_drift, "write_updates", return_value=[]
        ), mock.patch.object(
            fleet, "cmd_pins", return_value=0
        ), mock.patch.object(
            fleet,
            "kept_drift",
            return_value=fleet.Decision(
                fleet.DECISION_CLOSE, "nothing-to-deliver"
            ),
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake(
                    [("add", Result(1, "", "cannot add"))]
                ),
            )
        self.assertFalse(result.ok)
        self.assertFalse(result.checked)
        self.assertIn("cannot add", result.error)

    def test_a_long_probe_failure_reaches_the_review_intact(self):
        cause = 'line 25: unknown field "unknown_j"'
        message = "probes failed: loading manifest: " + "x" * 200 + "\n" + cause
        with mock.patch.object(
            fleet.keep_drift,
            "render_managed",
            side_effect=SystemExit(message),
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertIn(cause, result.error)
        verdict = fleet.review.classify(
            fleet.review.AXIS_CONFIG,
            fleet.review.RenderSet(True, True, {}),
            fleet.review.RenderSet(
                result.parsed,
                result.ok,
                result.files,
                result.error,
                checked=result.checked,
            ),
        )
        self.assertIn(cause, verdict.detail)

    def test_a_renderer_failure_is_a_render_rejection(self):
        with mock.patch.object(
            fleet.keep_drift,
            "render_managed",
            side_effect=SystemExit("renderer failed"),
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertTrue(result.parsed)
        self.assertTrue(result.checked)
        self.assertIn("renderer failed", result.error)
        verdict = fleet.review.classify(
            fleet.review.AXIS_CONFIG,
            fleet.review.RenderSet(True, True, {}),
            fleet.review.RenderSet(
                result.parsed,
                result.ok,
                result.files,
                result.error,
                checked=result.checked,
            ),
        )
        self.assertEqual(verdict.verdict, fleet.review.VERDICT_BREAKS)

    def test_the_clone_is_private_unique_and_removed(self):
        def clone(command, **kwargs):
            if "clone" in command:
                os.makedirs(command[-1])
            return Result()

        run = self.run_fake([("clone", clone)])
        with fleet._clone_checkout(NAME, run, "token") as first:
            parent = os.path.dirname(first)
            self.assertEqual(
                stat.S_IMODE(os.stat(parent).st_mode), 0o700
            )
            with fleet._clone_checkout(NAME, run, "token") as second:
                self.assertNotEqual(first, second)
        self.assertFalse(os.path.exists(parent))

    def test_preview_reports_a_planned_removal_as_a_deliverable(self):
        preview = fleet.Preview(
            ok=True,
            parsed=True,
            decision="nothing-to-deliver",
            diff="",
            error="",
            files={},
            notes=(),
            removals=(".github/workflows/fullsend-poll-jira.yml",),
        )
        out = io.StringIO()
        with mock.patch.object(
            fleet, "_clone_checkout", self.fake_clone
        ), mock.patch.object(fleet, "preview_tree", return_value=preview):
            code = fleet.cmd_preview(
                self.repo_manifest,
                NAME,
                run=self.run_fake([]),
                operator=lambda run: (fleet.Identity("tester"), "token"),
                out=out.write,
            )
        self.assertEqual(code, 1)
        self.assertIn("decision=removal-to-deliver", out.getvalue())

    def test_pins_failure_reason_prefers_the_rewriter_detail(self):
        notes = [
            "  FAIL .github/workflows/auto-merge.yaml: is not a YAML mapping\n"
            "  FAIL .github/workflows/dep-triage.yaml: is not a YAML mapping",
            "problem: the rewriter could not check the checkout after agent "
            "update; harness bases are moved, workflow pins are not",
        ]
        reason = fleet.pins_failure_reason(notes)
        self.assertTrue(
            reason.startswith(
                ".github/workflows/auto-merge.yaml: is not a YAML mapping"
            ),
            reason,
        )
        self.assertIn(".github/workflows/dep-triage.yaml", reason)
        self.assertIn("harness bases are moved", reason)

    def test_pins_failure_reason_keeps_a_lone_problem_line(self):
        notes = [
            "problem: .fullsend/harness/review.yaml has a base: pin but no "
            "agent in .fullsend/config.yaml registers it; add the agent or "
            "move the base by hand",
        ]
        reason = fleet.pins_failure_reason(notes)
        self.assertTrue(reason)
        self.assertIn(".fullsend/harness/review.yaml", reason)
        self.assertIn("no agent", reason)

    def test_a_pins_failure_reports_the_rewriter_detail(self):
        def pins(manifest, repo, checkout, run=None, out=print, build=None):
            out(
                "  FAIL .github/workflows/auto-merge.yaml: "
                "is not a YAML mapping"
            )
            out(
                "problem: the rewriter could not check the checkout after "
                "agent update; harness bases are moved, workflow pins are not"
            )
            return fleet.EXIT_CANNOT_CHECK

        with mock.patch.object(
            fleet.keep_drift, "render_managed", return_value=({}, [])
        ), mock.patch.object(
            fleet.keep_drift, "write_updates", return_value=[]
        ), mock.patch.object(fleet, "cmd_pins", side_effect=pins):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertFalse(result.checked)
        self.assertTrue(
            result.error.startswith(
                ".github/workflows/auto-merge.yaml: is not a YAML mapping"
            ),
            result.error,
        )
        self.assertIn("harness bases are moved", result.error)

    def test_preview_promotes_an_indented_fail_note(self):
        def pins(manifest, repo, checkout, run=None, out=print, build=None):
            out("  FAIL .github/workflows/x.yaml: is not a YAML mapping")
            return fleet.EXIT_PASS

        with mock.patch.object(
            fleet.keep_drift, "render_managed", return_value=({}, [])
        ), mock.patch.object(
            fleet.keep_drift, "write_updates", return_value=[]
        ), mock.patch.object(
            fleet, "cmd_pins", side_effect=pins
        ), mock.patch.object(
            fleet,
            "kept_drift",
            return_value=fleet.Decision(
                fleet.DECISION_CLOSE, "nothing-to-deliver"
            ),
        ):
            result = fleet.preview_tree(
                self.repo_manifest,
                NAME,
                self.tmp.name,
                run=self.run_fake([]),
            )
        self.assertTrue(result.ok, result.error)
        self.assertIn(
            "FAIL .github/workflows/x.yaml: is not a YAML mapping",
            result.notes,
        )

    def test_pins_failure_reason_keeps_a_rewriter_error_line(self):
        notes = [
            "error: .github/workflows/x.yaml: 'utf-8' codec can't decode "
            "byte 0xff",
            "problem: the rewriter could not check the checkout after agent "
            "update; harness bases are moved, workflow pins are not",
        ]
        reason = fleet.pins_failure_reason(notes)
        self.assertTrue(
            reason.startswith(
                ".github/workflows/x.yaml: 'utf-8' codec can't decode"
            ),
            reason,
        )
        self.assertIn("harness bases are moved", reason)


class ReviewCommentDriverTests(unittest.TestCase):
    """`review-comment` is the job's entry point; it must never traceback."""

    def test_a_missing_artifact_and_health_still_prints_a_comment(self):
        with tempfile.TemporaryDirectory() as root:
            out = io.StringIO()
            with mock.patch.object(fleet, "read_git_revision", return_value={}):
                code = fleet.cmd_review_comment(
                    os.path.join(root, "missing-status"),
                    "base",
                    "head",
                    "abc123",
                    health_path=os.path.join(root, "missing-health"),
                    health_exit="2",
                    out=out.write,
                )
        self.assertEqual(code, fleet.EXIT_PASS)
        text = out.getvalue()
        self.assertIn("could not read", text.lower())
        self.assertNotIn("Traceback", text)
        self.assertTrue(text.startswith("<!-- fleet-review head=abc123 -->"))

    def test_a_dispatch_artifact_from_another_revision_is_not_shown(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "stem")
            os.makedirs(directory)
            with open(os.path.join(directory, "revisions.json"), "w") as fh:
                json.dump({"manifest": RELATIVE, "base": "a", "head": "other"}, fh)
            with open(os.path.join(directory, "payload.json"), "w") as fh:
                fh.write('{"repos": []}')
            with open(os.path.join(directory, "table.txt"), "w") as fh:
                fh.write("verdict: pass\n")
            out = io.StringIO()
            with mock.patch.object(fleet, "read_git_revision", return_value={}):
                code = fleet.cmd_review_comment(
                    root,
                    "base",
                    "head",
                    "abc123",
                    event="workflow_dispatch",
                    gate_sha="other",
                    out=out.write,
                )
        self.assertEqual(code, fleet.EXIT_PASS)
        text = out.getvalue()
        self.assertIn("could not read", text.lower())
        self.assertIn("other", text)
        self.assertIn("abc123", text)


if __name__ == "__main__":
    unittest.main()
