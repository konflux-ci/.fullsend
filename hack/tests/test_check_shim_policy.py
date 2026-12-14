"""Tests for hack/check_shim_policy.py.

The seam is `check(manifest_text, policy_text, expected_drift_text)`, which
returns every problem with one manifest's shim-policy declarations. Expected
results come from KFLUXDP-1479's rules: only declared repositories, a single
runner label, real workflow events, and a policy entry paired with an
expected-drift declaration covering the shim (and the reverse).
"""

import os
import sys
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import check_shim_policy  # noqa: E402

SHIM = ".github/workflows/fullsend.yaml"

MANIFEST = """\
version: 1
github:
    fullsend_ref: v0.57.1
    repos:
        - name: konflux-ci/build-service
        - name: konflux-ci/image-controller
"""

POLICY = """\
version: 1
repos:
    - name: konflux-ci/build-service
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
      events: [issue_comment]
"""

EXPECTED = """\
version: 1
repos:
    - name: konflux-ci/build-service
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: runner and events are held by shim-policy.yaml
"""


class CheckShimPolicyTests(unittest.TestCase):
    def test_a_declared_repository_with_a_paired_declaration_passes(self):
        self.assertEqual(
            check_shim_policy.check(MANIFEST, POLICY, EXPECTED), []
        )

    def test_a_repository_listed_twice_is_a_problem(self):
        policy = POLICY + """    - name: konflux-ci/build-service
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
"""
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("listed twice" in problem for problem in problems), problems
        )

    def test_a_repository_the_manifest_does_not_declare_is_a_problem(self):
        policy = POLICY.replace("konflux-ci/build-service", "konflux-ci/other")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("not declared in the manifest beside it" in problem for problem in problems),
            problems,
        )

    def test_a_non_list_repos_is_a_problem_not_a_traceback(self):
        problems = check_shim_policy.check(MANIFEST, "version: 1\nrepos: 1\n", EXPECTED)
        self.assertTrue(
            any("has no repos list" in problem for problem in problems), problems
        )

    def test_duplicate_case_variant_waivers_are_rejected(self):
        expected = EXPECTED + """    - name: Konflux-CI/build-service
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: duplicate
"""
        problems = check_shim_policy.check(MANIFEST, POLICY, expected)
        self.assertTrue(
            any("lists" in problem and "twice" in problem for problem in problems),
            problems,
        )

    def test_a_prioritize_waiver_needs_a_prioritize_policy_entry(self):
        expected = """\
version: 1
repos:
    - name: konflux-ci/build-service
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: events
          - field: .github/workflows/prioritize.yml
            reason: runner
"""
        problems = check_shim_policy.check(MANIFEST, POLICY, expected)
        self.assertTrue(
            any(
                "declares drift on .github/workflows/prioritize.yml" in problem
                and "has no policy entry" in problem
                for problem in problems
            ),
            problems,
        )

    def test_a_date_like_label_is_a_problem(self):
        policy = POLICY.replace(
            "runs_on: ubuntu-26.04", 'runs_on: "1979-13-27"'
        )
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("not a string label" in problem for problem in problems),
            problems,
        )

    def test_a_caller_only_policy_does_not_cover_the_shim_waiver(self):
        policy = """\
version: 1
repos:
    - name: konflux-ci/build-service
      file: .github/workflows/prioritize.yml
      runner_image: ubuntu-24.04
"""
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("has no policy entry for" in problem for problem in problems),
            problems,
        )

    def test_pairing_ignores_repository_casing_and_entry_order(self):
        first = """\
version: 1
repos:
    - name: Konflux-CI/build-service
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
      events: [issue_comment]
    - name: konflux-ci/build-service
      file: .github/workflows/prioritize.yml
      runner_image: ubuntu-24.04
"""
        second = """\
version: 1
repos:
    - name: konflux-ci/build-service
      file: .github/workflows/prioritize.yml
      runner_image: ubuntu-24.04
    - name: Konflux-CI/build-service
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
      events: [issue_comment]
"""
        expected = EXPECTED.replace(
            "konflux-ci/build-service", "Konflux-CI/build-service"
        )
        self.assertEqual(check_shim_policy.check(MANIFEST, first, expected), [])
        self.assertEqual(check_shim_policy.check(MANIFEST, second, expected), [])

    def test_a_label_that_parses_as_a_non_string_is_rejected(self):
        for value in ("null", "123", "true"):
            policy = POLICY.replace(
                "runs_on: ubuntu-26.04", f'runs_on: "{value}"'
            )
            problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
            self.assertTrue(
                any("not a string label" in problem for problem in problems),
                (value, problems),
            )

    def test_a_file_is_required(self):
        policy = POLICY.replace("      file: .github/workflows/fullsend.yaml\n", "")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("file is not a managed runner file" in problem for problem in problems),
            problems,
        )

    def test_runs_on_applies_only_to_the_shim(self):
        policy = POLICY.replace(
            "      file: .github/workflows/fullsend.yaml",
            "      file: .github/workflows/prioritize.yml",
        )
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("runs_on applies only to" in problem for problem in problems),
            problems,
        )

    def test_a_repository_can_declare_more_than_one_file(self):
        policy = POLICY + """    - name: konflux-ci/build-service
      file: .github/workflows/prioritize.yml
      runner_image: ubuntu-24.04
"""
        self.assertEqual(check_shim_policy.check(MANIFEST, policy, EXPECTED), [])

    def test_an_unknown_key_is_a_problem(self):
        policy = POLICY.replace("runs_on:", "runner:")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("unknown key 'runner'" in problem for problem in problems), problems
        )

    def test_a_pattern_is_not_one_repository(self):
        policy = POLICY.replace("konflux-ci/build-service", "konflux-ci/*")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("pattern, not one repository" in problem for problem in problems),
            problems,
        )

    def test_a_runner_label_that_is_yaml_syntax_is_rejected(self):
        for value in ("#runner", "[self-hosted]"):
            policy = POLICY.replace(
                "runs_on: ubuntu-26.04", 'runs_on: "%s"' % value
            )
            problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
            self.assertTrue(
                any("not one runner label" in problem for problem in problems),
                (value, problems),
            )

    def test_an_entry_that_declares_nothing_is_a_problem(self):
        policy = (
            "version: 1\nrepos:\n"
            "    - name: konflux-ci/build-service\n"
            "      file: .github/workflows/fullsend.yaml\n"
        )
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any(
                "declares neither runs_on, runner_image nor events" in problem
                for problem in problems
            ),
            problems,
        )

    def test_runner_image_is_a_valid_key(self):
        policy = POLICY.replace(
            "      runs_on: ubuntu-26.04\n",
            "      runs_on: ubuntu-26.04\n      runner_image: ubuntu-26.04\n",
        )
        self.assertEqual(check_shim_policy.check(MANIFEST, policy, EXPECTED), [])

    def test_a_runner_image_that_is_yaml_syntax_is_rejected(self):
        policy = POLICY.replace(
            "      runs_on: ubuntu-26.04\n",
            '      runner_image: "#runner"\n',
        )
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("runner_image is not one runner label" in problem for problem in problems),
            problems,
        )

    def test_a_non_string_drift_field_is_a_problem_not_a_traceback(self):
        expected = EXPECTED.replace(
            "field: .github/workflows/fullsend.yaml",
            "field: [.github/workflows/fullsend.yaml]",
        )
        problems = check_shim_policy.check(MANIFEST, POLICY, expected)
        self.assertTrue(
            any("no expected-drift declaration" in problem for problem in problems),
            problems,
        )

    def test_runs_on_is_one_runner_label_not_a_list(self):
        policy = POLICY.replace("runs_on: ubuntu-26.04", "runs_on: [ubuntu-26.04]")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("runs_on is not one runner label" in problem for problem in problems),
            problems,
        )

    def test_events_must_be_real_workflow_events(self):
        policy = POLICY.replace("[issue_comment]", "[issue_comments]")
        problems = check_shim_policy.check(MANIFEST, policy, EXPECTED)
        self.assertTrue(
            any("events names issue_comments" in problem for problem in problems),
            problems,
        )

    def test_a_policy_entry_without_a_declaration_is_a_problem(self):
        problems = check_shim_policy.check(MANIFEST, POLICY, None)
        self.assertTrue(
            any("no expected-drift declaration" in problem for problem in problems),
            problems,
        )

    def test_a_declaration_without_a_policy_entry_is_a_problem(self):
        expected = EXPECTED + """    - name: konflux-ci/image-controller
      fields:
          - field: .github/workflows/fullsend.yaml
            reason: events are held by shim-policy.yaml
"""
        problems = check_shim_policy.check(MANIFEST, POLICY, expected)
        self.assertTrue(
            any("has no policy entry" in problem for problem in problems),
            problems,
        )

    def test_an_unparseable_expected_drift_file_is_reported(self):
        problems = check_shim_policy.check(MANIFEST, POLICY, "repos: [\n")
        self.assertTrue(
            any("expected-drift file does not parse" in problem for problem in problems),
            problems,
        )

    def test_a_declaration_for_another_field_does_not_cover_the_shim(self):
        expected = EXPECTED.replace(
            ".github/workflows/fullsend.yaml", ".fullsend/config.yaml"
        )
        problems = check_shim_policy.check(MANIFEST, POLICY, expected)
        self.assertTrue(
            any("no expected-drift declaration" in problem for problem in problems),
            problems,
        )


if __name__ == "__main__":
    unittest.main()
