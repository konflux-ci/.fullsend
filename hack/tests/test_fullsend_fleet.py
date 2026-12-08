"""Tests for the local operator loop wrapper, skills/fullsend-fleet.

Two seams per command: the entry point (does the file and process I/O) and the
delegation function it calls (text in, verdict and exit status out, no I/O).
The delegation tests patch a rule inside a hack/ tool and expect the wrapper's
verdict to move with it, so a copied rule fails them.
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(HACK)
_spec = importlib.util.spec_from_file_location(
    "fullsend_fleet", os.path.join(ROOT, "skills", "fullsend-fleet", "fleet.py")
)
fleet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fleet)

PIN = "v0.57.1\n"
NAME = "konflux-ci/x"
FIXTURE = """\
version: 1
github:
  mint_url: https://mint.fullsend.sh
  fullsend_ref: {ref}
  repos:
    - name: {name}
      config:
        version: "1"
        tracker:
          github:
            allowed_targets:
              repos: [{name}]
"""


def manifest(ref="v0.57.1", runner_tags=None, tracker_repo=NAME):
    github = {
        "mint_url": "https://mint.fullsend.sh",
        "fullsend_ref": ref,
        "repos": [
            {
                "name": NAME,
                "config": {
                    "version": "1",
                    "tracker": {
                        "github": {"allowed_targets": {"repos": [tracker_repo]}}
                    },
                },
            }
        ],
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
        verdict = fleet.judge_validate(PIN, {"repos.yaml": manifest()})
        self.assertEqual(verdict.exit_status, 0)
        self.assertIn("verdict: pass", verdict.text)

    def test_a_manifest_pinned_elsewhere_fails(self):
        verdict = fleet.judge_validate(PIN, {"repos.yaml": manifest("v0.56.1")})
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("is not the fleet pin", verdict.text)

    def test_the_pin_rule_is_the_tools_not_the_wrappers(self):
        """Change the tool's rule and the wrapper's verdict changes with it."""
        failing = fleet.judge_validate(PIN, {"repos.yaml": manifest("v0.56.1")})
        self.assertEqual(failing.exit_status, 1)
        with mock.patch.object(
            fleet.check_fleet_pin, "check_manifest_text", return_value=[]
        ):
            passing = fleet.judge_validate(PIN, {"repos.yaml": manifest("v0.56.1")})
        self.assertEqual(passing.exit_status, 0)

    def test_a_failing_expected_drift_file_fails(self):
        text = "repos:\n  - name: konflux-ci/not-declared\n"
        verdict = fleet.judge_validate(
            PIN, {"repos.yaml": manifest()}, {"repos.yaml": text}
        )
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("not declared", verdict.text)

    def test_a_failing_cli_check_fails(self):
        verdict = fleet.judge_validate(
            PIN, {"repos.yaml": manifest()}, cli_checks=[("overlap", 1, "FAIL x")]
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


class PlanTests(unittest.TestCase):
    def plan(self, base, head):
        return fleet.judge_plan(
            {"manifests/konflux-ci/repos.yaml": json.loads(base)},
            {"manifests/konflux-ci/repos.yaml": json.loads(head)},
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

    def test_the_install_commands_never_pass_direct(self):
        dry, install = fleet.install_commands("/b/fullsend", "m.yaml")
        self.assertIn("--dry-run", dry)
        self.assertNotIn("--dry-run", install)
        for command in (dry, install):
            self.assertNotIn("--direct", command)
            self.assertIn("install", command)

    def test_a_probe_build_for_another_pin_is_refused(self):
        verdict = fleet.judge_probe("abc", "def")
        self.assertEqual(verdict.exit_status, 1)
        self.assertIn("hack/probes/build.sh", verdict.text)

    def test_a_matching_probe_build_is_allowed(self):
        self.assertEqual(fleet.judge_probe("abc", "abc").exit_status, 0)

    def test_a_manifest_pin_that_disagrees_stops(self):
        verdict = fleet.judge_manifest_pin(PIN, manifest("v0.56.1"))
        self.assertEqual(verdict.exit_status, 2)
        self.assertIn("v0.56.1", verdict.text)


class Result:
    def __init__(self, code=0, out="", err=""):
        self.returncode = code
        self.stdout = out
        self.stderr = err


class LocalFixture(unittest.TestCase):
    """A temp pin and a prebuilt pinned CLI, so no test reaches the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (
            fleet.BUILD_ROOT,
            fleet.PIN_FILE,
            fleet.PROBE_RECORD_PATHS,
            fleet.ROOT,
        )
        self.addCleanup(self.restore)
        build = os.path.join(self.tmp.name, "build", "v0.57.1")
        os.makedirs(build)
        for name in ("fullsend", "validate-manifest"):
            with open(os.path.join(build, name), "w", encoding="utf-8"):
                pass
        revision = os.path.join(build, "fullsend-source-revision")
        with open(revision, "w", encoding="utf-8") as handle:
            handle.write("abc\n")
        probe = os.path.join(self.tmp.name, "probe-revision")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("abc\n")
        fleet.BUILD_ROOT = os.path.join(self.tmp.name, "build")
        fleet.PROBE_RECORD_PATHS = (probe,)
        fleet.PIN_FILE = os.path.join(self.tmp.name, "fullsend.pin")
        with open(fleet.PIN_FILE, "w", encoding="utf-8") as handle:
            handle.write(PIN)
        fleet.ROOT = self.tmp.name
        self.repo_manifest = os.path.join(
            self.tmp.name, "manifests", "konflux-ci", "repos.yaml"
        )
        os.makedirs(os.path.dirname(self.repo_manifest))
        self.repo_text = manifest()
        with open(self.repo_manifest, "w", encoding="utf-8") as handle:
            handle.write(self.repo_text)

    def restore(self):
        (
            fleet.BUILD_ROOT,
            fleet.PIN_FILE,
            fleet.PROBE_RECORD_PATHS,
            fleet.ROOT,
        ) = self.saved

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
            return Result()

        return run

    def whoami(self, seen):
        def operator(run):
            seen.append("who")
            return "tester", "token"

        return operator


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

    def test_validate_overlap_covers_every_manifest_not_just_the_named_one(self):
        second = os.path.join(
            self.tmp.name, "manifests", "konflux-ci", "release-team", "repos.yaml"
        )
        os.makedirs(os.path.dirname(second))
        with open(second, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        calls = []
        responses = [
            ("check-manifest-overlap.sh", Result(0, "checked 2")),
            ("validate-manifest", Result(0, "")),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_validate(
                [self.repo_manifest], run=self.run_fake(responses, calls)
            )
        self.assertEqual(code, 0, out.getvalue())
        overlap = next(
            call
            for call in calls
            if any("check-manifest-overlap.sh" in part for part in call)
        )
        self.assertIn(second, overlap)

    def test_status_entry_prints_the_login_before_the_drift(self):
        seen = []
        responses = [
            ("merge-base", Result(0, "base-sha\n")),
            ("show", Result(0, self.repo_text)),
            ("status", Result(1, payload(["roles"]))),
        ]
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
                operator=lambda run: ("tester", "token"),
            )
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn("origin/main", out.getvalue())

    def test_plan_entry_reads_both_revisions(self):
        responses = [
            ("ls-tree", Result(0, "manifests/konflux-ci/repos.yaml\n")),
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


class ApplyEntryTests(LocalFixture):
    def manifest_file(self):
        path = os.path.join(self.tmp.name, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(manifest())
        return path

    def test_apply_dry_runs_then_installs_and_prints_the_manifest_diff(self):
        manifest_path = self.manifest_file()
        calls = []
        responses = [
            ("status", Result(0, "")),
            ("--dry-run", Result(0, "would update")),
            ("diff", Result(0, "--- a/repos.yaml\n+++ b/repos.yaml\n")),
        ]
        seen = []

        def install(command):
            return Result(0, "opened a pull request")

        responses.insert(2, (["repos", "install", "-f"], install))
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_apply(
                manifest_path,
                run=self.run_fake(responses, calls, seen),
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
                    [("status", Result(0, " M repos.yaml"))], calls, seen
                ),
                operator=self.whoami(seen),
            )
        self.assertEqual(code, 1)
        self.assertIn("dirty", out.getvalue())
        self.assertFalse(any("install" in call for call in calls))

    def test_the_apply_entry_point_refuses_direct(self):
        manifest_path = self.manifest_file()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            fleet.main(["apply", manifest_path, "--direct"])
        self.assertEqual(caught.exception.code, 2)


class FixupTests(unittest.TestCase):
    def test_fixup_says_it_waits_for_1479(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_fixup("m.yaml")
        self.assertEqual(code, 2)
        self.assertIn("KFLUXDP-1479", out.getvalue())


if __name__ == "__main__":
    unittest.main()
