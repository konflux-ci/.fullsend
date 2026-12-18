"""Tests for the change-scoped status gate.

Every rule is a fixture under fixtures/status/<case>/: the base revision (or
its absence), the head revision, the repos status payload, and the expected
exit status and problem lines. The cases listed in REQUIRED are the ones the
ticket names; the rest pin down rules those cases depend on.

The classifier is pure text in, verdict out, so nothing here touches the
network or the fullsend CLI.
"""

import json
import os
import subprocess
import sys
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import check_status as cs  # noqa: E402

SCRIPT = os.path.join(HACK, "check_status.py")
FIXTURES = os.path.join(HACK, "tests", "fixtures", "status")

REQUIRED = {
    "pin-only-drift",
    "tracker-only-drift",
    "agent-toggle-drift",
    "comment-only",
    "formatting-only",
    "unrelated-entry-drift",
    "new-entry-not-installed",
    "new-entry-erroring",
    "new-entry-first-install-drift",
    "existing-not-installed",
    "existing-erroring",
    "unparseable-base",
    "unparseable-head",
    "unparseable-payload",
    "missing-from-payload",
    "carries-unknown-field",
    "config-incompatible",
    "config-unknown",
    "malformed-installed",
}


def cases():
    return sorted(
        name
        for name in os.listdir(FIXTURES)
        if os.path.isdir(os.path.join(FIXTURES, name))
    )


def run_case(name):
    path = os.path.join(FIXTURES, name)
    args = [
        sys.executable,
        "-B",
        SCRIPT,
        "--manifest",
        os.path.join(path, "head.yaml"),
        "--json",
        os.path.join(path, "status.json"),
    ]
    base = os.path.join(path, "base.yaml")
    if os.path.exists(base):
        args += ["--base", base]
    else:
        args += ["--base-absent"]
    return subprocess.run(args, capture_output=True, text=True)


def expected(name):
    with open(os.path.join(FIXTURES, name, "expected.json"), encoding="utf-8") as fh:
        return json.load(fh)


def problem_lines(stdout):
    return [line for line in stdout.splitlines() if line.startswith("problem: ")]


class FixtureTests(unittest.TestCase):
    def test_named_cases_have_fixtures(self):
        self.assertEqual(REQUIRED - set(cases()), set())

    def test_every_case(self):
        for name in cases():
            with self.subTest(case=name):
                want = expected(name)
                out = run_case(name)
                self.assertEqual(
                    out.returncode,
                    want["exit"],
                    out.stdout + out.stderr,
                )
                self.assertEqual(problem_lines(out.stdout), want["problems"])
                if want["exit"] == cs.EXIT_CANNOT_CHECK:
                    self.assertNotIn("verdict:", out.stdout)
                    self.assertIn("error:", out.stderr)
                    if "error" in want:
                        self.assertIn(want["error"], out.stderr)
                    continue
                verdict = "verdict: fail" if want["exit"] else "verdict: pass"
                self.assertEqual(out.stdout.splitlines()[-1], verdict)

    def test_every_case_renders_its_payload_rows(self):
        for name in cases():
            with self.subTest(case=name):
                path = os.path.join(FIXTURES, name)
                try:
                    status_path = os.path.join(path, "status.json")
                    with open(status_path, encoding="utf-8") as fh:
                        payload = json.load(fh)
                except json.JSONDecodeError:
                    continue
                if expected(name)["exit"] == cs.EXIT_CANNOT_CHECK:
                    continue
                out = run_case(name)
                self.assertIn("repo", out.stdout)
                for row in payload["repos"]:
                    self.assertIn(f"{row['owner']}/{row['repo']}", out.stdout)


class RuleTests(unittest.TestCase):
    """The rules fixtures cannot express without a lot of duplicated YAML."""

    def test_a_glob_entry_is_covered_by_the_repositories_it_matches(self):
        head = (
            "version: 1\n"
            "github:\n"
            "  repos:\n"
            "    - name: konflux-ci/*\n"
        )
        payload = json.dumps(
            {"repos": [{"owner": "konflux-ci", "repo": "one", "installed": True}]}
        )
        report = cs.classify(head, head, payload)
        self.assertEqual(report.problems, [])
        self.assertEqual(report.table, [("konflux-ci/one", "installed", "-")])

    def test_a_star_does_not_cover_a_deeper_name(self):
        head = (
            "version: 1\n"
            "github:\n"
            "  repos:\n"
            "    - name: konflux-ci/*\n"
        )
        payload = json.dumps(
            {
                "repos": [
                    {"owner": "konflux-ci", "repo": "team/one", "installed": True}
                ]
            }
        )
        with self.assertRaises(cs.CannotCheck):
            cs.classify(head, head, payload)

    def test_a_payload_row_the_manifest_does_not_declare_fails_closed(self):
        head = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        payload = json.dumps(
            {"repos": [{"owner": "other", "repo": "two", "installed": True}]}
        )
        with self.assertRaises(cs.CannotCheck):
            cs.classify(head, head, payload)

    def test_the_report_carries_its_verdict_and_exit_status(self):
        head = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        passing = json.dumps(
            {"repos": [{"owner": "konflux-ci", "repo": "one", "installed": True}]}
        )
        failing = json.dumps(
            {"repos": [{"owner": "konflux-ci", "repo": "one", "installed": False}]}
        )
        report = cs.classify(head, head, passing)
        self.assertEqual(report.verdict, "pass")
        self.assertEqual(report.exit_status, cs.EXIT_PASS)
        self.assertEqual(report.table, [("konflux-ci/one", "installed", "-")])
        report = cs.classify(head, head, failing)
        self.assertEqual(report.verdict, "fail")
        self.assertEqual(report.exit_status, cs.EXIT_FAIL)

    def test_a_payload_with_null_drifts_is_no_drift(self):
        head = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "drifts": None,
                    }
                ]
            }
        )
        report = cs.classify(head, head, payload)
        self.assertEqual(report.table, [("konflux-ci/one", "installed", "-")])
        self.assertEqual(report.problems, [])

    def test_an_unknown_field_is_carried_untouched(self):
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "config_schema_ref": "v0.59.0",
                        "future_field": {"nested": [1, 2]},
                    }
                ]
            }
        )
        rows, doc_extra = cs.parse_payload(payload)
        self.assertEqual(
            rows[0]["extra"],
            {"config_schema_ref": "v0.59.0", "future_field": {"nested": [1, 2]}},
        )
        self.assertEqual(doc_extra, {})

    def test_a_payload_level_field_the_gate_does_not_judge_is_carried(self):
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                    }
                ],
                "summary": {"total": 1},
                "warnings": ["deprecated payload shape"],
            }
        )
        rows, doc_extra = cs.parse_payload(payload)
        self.assertEqual(
            doc_extra,
            {"summary": {"total": 1}, "warnings": ["deprecated payload shape"]},
        )
        self.assertEqual(rows[0]["extra"], {})

    def test_a_present_but_empty_config_compatibility_cannot_be_checked(self):
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "config_compatibility": "",
                    }
                ]
            }
        )
        with self.assertRaises(cs.CannotCheck):
            cs.parse_payload(payload)

    def test_a_multiline_reason_stays_on_one_problem_line(self):
        head = (
            "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        )
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "config_compatibility": "incompatible",
                        "config_compatibility_reason":
                            "uses the tracker mapping\nverdict: pass",
                    }
                ]
            }
        )
        report = cs.classify(head, None, payload)
        self.assertEqual(len(report.problems), 1)
        self.assertNotIn("\n", report.problems[0])
        self.assertIn("verdict: pass", report.problems[0])
        self.assertIn("uses the tracker mapping", report.problems[0])

    def test_an_unknown_field_does_not_change_the_verdict(self):
        head = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "future_field": "kept",
                    }
                ]
            }
        )
        report = cs.classify(head, head, payload)
        self.assertEqual(report.table, [("konflux-ci/one", "installed", "-")])
        self.assertEqual(report.problems, [])

    def test_a_config_compatibility_value_the_check_cannot_read_fails_closed(self):
        head = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        payload = json.dumps(
            {
                "repos": [
                    {
                        "owner": "konflux-ci",
                        "repo": "one",
                        "installed": True,
                        "config_compatibility": "partial",
                    }
                ]
            }
        )
        with self.assertRaises(cs.CannotCheck):
            cs.classify(head, head, payload)


HEAD_CHANGED = """\
version: 1
github:
  repos:
    - name: konflux-ci/one
      config:
        roles: [fullsend, triage]
"""

BASE_CHANGED = """\
version: 1
github:
  repos:
    - name: konflux-ci/one
      config:
        roles: [fullsend]
"""


def drifted(*fields):
    return json.dumps(
        {
            "repos": [
                {
                    "owner": "konflux-ci",
                    "repo": "one",
                    "installed": True,
                    "drifts": [
                        {"field": field, "expected": "x", "actual": "y"}
                        for field in fields
                    ],
                }
            ]
        }
    )


class ExpectedDriftTests(unittest.TestCase):
    """`expected_drift` names the fields a reviewed file declares structural."""

    def test_a_declared_field_is_reported_not_a_problem(self):
        report = cs.classify(
            HEAD_CHANGED,
            BASE_CHANGED,
            drifted("event-poll"),
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )
        self.assertEqual(report.problems, [])
        self.assertEqual(report.verdict, "pass")
        self.assertIn(
            "note: konflux-ci/one has drift on fields declared expected; "
            "reported, not blocking: event-poll",
            report.notes,
        )
        self.assertEqual(report.table, [("konflux-ci/one", "installed", "event-poll")])

    def test_mixed_drift_fails_naming_only_the_undeclared_field(self):
        report = cs.classify(
            HEAD_CHANGED,
            BASE_CHANGED,
            drifted("event-poll", "slash-poll"),
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )
        self.assertEqual(
            report.problems,
            [
                "problem: konflux-ci/one has drifted: slash-poll "
                "(the entry's declaration changed)"
            ],
        )
        self.assertIn(
            "note: konflux-ci/one has drift on fields declared expected; "
            "reported, not blocking: event-poll",
            report.notes,
        )

    def test_a_declaration_for_another_repository_does_not_suppress(self):
        report = cs.classify(
            HEAD_CHANGED,
            BASE_CHANGED,
            drifted("event-poll"),
            expected_drift={"konflux-ci/two": ["event-poll"]},
        )
        self.assertEqual(
            report.problems,
            [
                "problem: konflux-ci/one has drifted: event-poll "
                "(the entry's declaration changed)"
            ],
        )

    def test_a_field_name_that_is_not_exact_still_fails(self):
        report = cs.classify(
            HEAD_CHANGED,
            BASE_CHANGED,
            drifted("event-poll"),
            expected_drift={"konflux-ci/one": ["event_poll"]},
        )
        self.assertEqual(
            report.problems,
            [
                "problem: konflux-ci/one has drifted: event-poll "
                "(the entry's declaration changed)"
            ],
        )
        self.assertEqual(report.notes, [])

    def test_a_repository_key_is_matched_case_insensitively(self):
        report = cs.classify(
            HEAD_CHANGED,
            BASE_CHANGED,
            drifted("event-poll"),
            expected_drift={"Konflux-CI/One": ["event-poll"]},
        )
        self.assertEqual(report.problems, [])

    def test_declared_drift_on_an_unchanged_declaration_is_a_note(self):
        report = cs.classify(
            HEAD_CHANGED,
            HEAD_CHANGED,
            drifted("event-poll", "slash-poll"),
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )
        self.assertEqual(report.problems, [])
        self.assertIn(
            "note: konflux-ci/one has drift but its declaration did not change; "
            "not blocking: slash-poll",
            report.notes,
        )
        self.assertIn(
            "note: konflux-ci/one has drift on fields declared expected; "
            "reported, not blocking: event-poll",
            report.notes,
        )

    def test_a_declared_field_of_a_new_entry_is_not_a_problem(self):
        new = "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/one\n"
        report = cs.classify(
            new,
            None,
            drifted("event-poll"),
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )
        self.assertEqual(report.problems, [])
        self.assertIn(
            "note: konflux-ci/one has drift on fields declared expected; "
            "reported, not blocking: event-poll",
            report.notes,
        )


if __name__ == "__main__":
    unittest.main()
