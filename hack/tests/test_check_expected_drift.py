"""Tests for the expected-drift validator.

`expected-drift.yaml` sits beside the manifest it qualifies. The validator is
two seams: `check`, which takes the declaration and its manifest as text, and
the command line, which takes the same pair as a file and its sibling. Every
rule about the file's shape is a review rule, so each test names the rule it
protects. Nothing here reaches the network or the fullsend CLI.
"""

import os
import subprocess
import sys
import tempfile
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import check_expected_drift as ce  # noqa: E402

SCRIPT = os.path.join(HACK, "check_expected_drift.py")

MANIFEST = """\
version: 1
github:
    repos:
        - name: konflux-ci/one
        - name: konflux-ci/two
"""

DECLARED = """\
version: 1
repos:
    - name: konflux-ci/one
      fields:
        - field: event-poll
          reason: >-
            No agent takes a GitLab event in this project, so the schedule
            that would dispatch one is intentionally off.
"""


DECLARED_NO_REASON = """\
version: 1
repos:
    - name: konflux-ci/one
      fields:
        - field: event-poll
"""


def run_cli(manifest_text, drift_text, explicit=None):
    with tempfile.TemporaryDirectory() as tmp:
        manifest = os.path.join(tmp, "repos.yaml")
        with open(manifest, "w", encoding="utf-8") as handle:
            handle.write(manifest_text)
        args = [sys.executable, "-B", SCRIPT, "--manifest", manifest]
        if drift_text is not None:
            drift = explicit or os.path.join(tmp, "expected-drift.yaml")
            with open(drift, "w", encoding="utf-8") as handle:
                handle.write(drift_text)
            if explicit:
                args += ["--expected-drift", drift]
        return subprocess.run(args, capture_output=True, text=True)


class CleanTests(unittest.TestCase):
    def test_a_declaration_beside_its_manifest_is_clean(self):
        out = run_cli(MANIFEST, DECLARED)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("ok:", out.stdout)
        self.assertNotIn("problem:", out.stdout)

class ProblemTests(unittest.TestCase):
    def assert_problem(self, drift_text, fragment, manifest_text=MANIFEST):
        out = run_cli(manifest_text, drift_text)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn(f"problem: ", out.stdout)
        self.assertIn(fragment, out.stdout)

    def test_a_project_the_manifest_does_not_declare_is_a_problem(self):
        self.assert_problem(
            DECLARED.replace("konflux-ci/one", "konflux-ci/three"),
            "project konflux-ci/three is not declared in the manifest beside it",
        )

    def test_a_field_without_a_reason_is_a_problem(self):
        self.assert_problem(
            DECLARED_NO_REASON,
            "project konflux-ci/one field event-poll has no reason",
        )

    def test_a_field_listed_twice_is_a_problem(self):
        self.assert_problem(
            DECLARED + "        - field: event-poll\n          reason: again\n",
            "project konflux-ci/one lists field event-poll twice",
        )

    def test_a_project_listed_twice_is_a_problem(self):
        self.assert_problem(
            DECLARED
            + "    - name: konflux-ci/one\n      fields:\n"
            + "        - field: slash-poll\n          reason: again\n",
            "project konflux-ci/one is listed twice",
        )

    def test_a_declaration_that_does_not_parse_is_a_problem(self):
        self.assert_problem(
            "version: 1\nrepos: [\n",
            "does not parse as YAML",
        )

    def test_a_file_with_no_repos_list_is_a_problem(self):
        self.assert_problem("version: 1\n", "has no repos list")

    def test_a_version_other_than_one_is_a_problem(self):
        self.assert_problem("version: 2\nrepos: []\n", "version is 2, not 1")

    def test_a_declaration_for_a_wildcard_is_a_problem(self):
        # The consumers look up a concrete repository name, so a pattern here
        # would never match and would look fine forever.
        manifest = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/*\n"
        self.assert_problem(
            DECLARED.replace("konflux-ci/one", "konflux-ci/*"),
            "project konflux-ci/* is a pattern, not one repository",
            manifest_text=manifest,
        )

    def test_a_repeated_repos_key_is_a_problem(self):
        # yaml.safe_load keeps the last value, dropping the first list.
        self.assert_problem(
            DECLARED
            + "repos:\n"
            + "    - name: konflux-ci/two\n      fields:\n"
            + "        - field: jira-poll\n          reason: again\n",
            "duplicate key 'repos'",
        )

    def test_a_repeated_fields_key_is_a_problem(self):
        self.assert_problem(
            """\
version: 1
repos:
    - name: konflux-ci/one
      fields:
        - field: event-poll
          reason: first
      fields:
        - field: slash-poll
          reason: second
""",
            "duplicate key 'fields'",
        )

    def test_a_field_entry_with_no_field_name_is_a_problem(self):
        self.assert_problem(
            DECLARED.replace("        - field: event-poll", "        - field: \"\""),
            "project konflux-ci/one has a field entry with no field name",
        )

    def test_a_project_name_is_declared_case_insensitively(self):
        out = run_cli(
            MANIFEST,
            DECLARED.replace("konflux-ci/one", "Konflux-CI/One"),
        )
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_an_empty_declaration_is_clean(self):
        # The ticket ships empty files beside manifests: a valid file that
        # declares nothing must pass, not be rejected as "lists no projects".
        out = run_cli(MANIFEST, "version: 1\nrepos: []\n")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

class FunctionTests(unittest.TestCase):
    def test_a_clean_pair_has_no_problems(self):
        self.assertEqual(ce.check(DECLARED, MANIFEST), [])

    def test_a_problem_is_plain_text_the_caller_can_place(self):
        problems = ce.check(
            DECLARED.replace("konflux-ci/one", "konflux-ci/three"), MANIFEST
        )
        self.assertEqual(
            problems,
            ["project konflux-ci/three is not declared in the manifest beside it"],
        )

    def test_a_glob_declares_the_projects_it_matches(self):
        manifest = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/*\n"
        self.assertEqual(ce.check(DECLARED, manifest), [])


class CannotCheckTests(unittest.TestCase):
    def test_no_sibling_file_is_clean_because_nothing_is_declared(self):
        out = run_cli(MANIFEST, None)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("no expected-drift file", out.stdout)

    def test_an_explicitly_named_file_that_is_absent_cannot_be_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = os.path.join(tmp, "repos.yaml")
            with open(manifest, "w", encoding="utf-8") as handle:
                handle.write(MANIFEST)
            out = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    SCRIPT,
                    "--manifest",
                    manifest,
                    "--expected-drift",
                    os.path.join(tmp, "nope.yaml"),
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("no such expected-drift file", out.stderr)

    def test_an_empty_explicit_file_name_cannot_be_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = os.path.join(tmp, "repos.yaml")
            with open(manifest, "w", encoding="utf-8") as handle:
                handle.write(MANIFEST)
            out = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    SCRIPT,
                    "--manifest",
                    manifest,
                    "--expected-drift=",
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(out.returncode, 2)
        self.assertIn("--expected-drift needs a value", out.stderr)

    def test_a_manifest_that_does_not_parse_cannot_be_checked(self):
        out = run_cli("version: 1\ngithub: [\n", DECLARED)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("does not parse as YAML", out.stderr)

    def test_a_missing_manifest_cannot_be_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            drift = os.path.join(tmp, "expected-drift.yaml")
            with open(drift, "w", encoding="utf-8") as handle:
                handle.write(DECLARED)
            out = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    SCRIPT,
                    "--manifest",
                    os.path.join(tmp, "nope.yaml"),
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("error:", out.stderr)


if __name__ == "__main__":
    unittest.main()
