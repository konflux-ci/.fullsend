"""Tests for the nightly drift report's decision and rendering.

Two seams, both offline: `build_report`, which takes the manifest, the
`repos status --json` payload, the run URL and the existing drift issues as
data, and the command line, which takes the same inputs as files. The
expected issue bodies are known-good literals written out from the ticket's
rules, never re-rendered from the code under test.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import drift_report as dr  # noqa: E402

SCRIPT = os.path.join(HACK, "drift_report.py")
RUN = "https://github.com/konflux-ci/.fullsend/actions/runs/123"

BODY_ONE = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `.github/workflows/fullsend.yml`
  - expected: `x`
  - actual: `y`

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""

BODY_ESCAPED = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `.github/workflows/fullsend.yml`
  - expected: ``a`b c``
  - actual: `y`

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""

BODY_SPACE = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `.github/workflows/fullsend.yml`
  - expected: ` `
  - actual: `y`

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""

BODY_MIXED = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `slash-poll`
  - expected: `active`
  - actual: `inactive`

Expected drift, not tracked here (`expected-drift.yaml` beside the manifest): `event-poll`.

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""

BODY_DECLARED_ESCAPED = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `slash-poll`
  - expected: `active`
  - actual: `inactive`

Expected drift, not tracked here (`expected-drift.yaml` beside the manifest): ``a`b c``.

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""

OTHER_RUN = "https://github.com/konflux-ci/.fullsend/actions/runs/456"

BODY_SORTED = """\
<!-- fullsend drift: konflux-ci/one -->

`konflux-ci/one` no longer matches its fullsend manifest declaration.
The drifted fields are listed below, sorted by name.

- `alpha`
  - expected: `b`
  - actual: `c`
- `zeta`
  - expected: `e`
  - actual: `a`

Observed by: https://github.com/konflux-ci/.fullsend/actions/runs/123
"""


def manifest(*names):
    return yaml.safe_dump(
        {"version": 1, "github": {"repos": [{"name": name} for name in names]}}
    )


def payload(*repos):
    return json.dumps({"repos": list(repos)})


def row(name, installed=True, drifts=None, error=None, compatibility=None):
    owner, repo = name.split("/")
    record = {"owner": owner, "repo": repo, "installed": installed}
    if drifts is not None:
        record["drifts"] = drifts
    if error is not None:
        record["error"] = error
    if compatibility is not None:
        record["config_compatibility"] = compatibility
    return record


def drift(field, expected="x", actual="y"):
    return {"field": field, "expected": expected, "actual": actual}


def issue(number, name, state="open"):
    return {"number": number, "title": f"fullsend drift: {name}", "state": state}


def report(manifest_text, payload_text, run_url=RUN, issues=(), expected_drift=()):
    return dr.build_report(
        manifest_text, payload_text, run_url, list(issues), expected_drift
    )


class NoneTests(unittest.TestCase):
    def test_a_converged_repo_with_no_issue_gets_none(self):
        self.assertEqual(
            report(manifest("konflux-ci/one"), payload(row("konflux-ci/one"))),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class OpenTests(unittest.TestCase):
    def test_a_drifted_repo_with_no_issue_opens_one(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "open",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": BODY_ONE,
                }
            ],
        )


class UpdateTests(unittest.TestCase):
    def test_a_drifted_repo_with_an_open_issue_updates_it(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
                issues=[issue(7, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "update",
                    "issue": 7,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": BODY_ONE,
                }
            ],
        )


class ReopenTests(unittest.TestCase):
    def test_a_drifted_repo_with_a_closed_issue_reopens_it(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
                issues=[issue(9, "konflux-ci/one", "closed")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "reopen",
                    "issue": 9,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": BODY_ONE,
                }
            ],
        )


class CloseTests(unittest.TestCase):
    def test_a_converged_repo_closes_its_open_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one")),
                issues=[issue(5, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "close",
                    "issue": 5,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class ErrorTests(unittest.TestCase):
    def test_an_error_does_not_open_an_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one", installed=False, error="boom")),
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )

    def test_an_error_does_not_close_an_open_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one", error="boom")),
                issues=[issue(3, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )

    def test_an_error_does_not_update_an_open_issue_either(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        error="boom",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
                issues=[issue(3, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class CompatibilityTests(unittest.TestCase):
    def test_an_incompatible_row_does_not_close_an_open_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one", compatibility="incompatible")),
                issues=[issue(3, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )

    def test_an_unknown_row_does_not_open_an_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        compatibility="unknown",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )

    def test_an_incompatible_row_does_not_update_an_open_issue(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        compatibility="incompatible",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
                issues=[issue(3, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class UnmentionedTests(unittest.TestCase):
    def test_an_open_issue_for_a_repo_the_payload_omits_gets_none(self):
        # This report sees one manifest. The issue may belong to another
        # manifest, so absence here is not proof the repository is unmanaged.
        self.assertEqual(
            report(
                manifest(),
                payload(),
                issues=[issue(4, "konflux-ci/one", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )

    def test_a_closed_issue_for_a_repo_the_payload_omits_gets_none(self):
        self.assertEqual(
            report(
                manifest(),
                payload(),
                issues=[issue(4, "konflux-ci/one", "closed")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "none",
                    "issue": None,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class BodyTests(unittest.TestCase):
    def test_drifted_fields_are_sorted_by_name_in_the_body(self):
        records = report(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[drift("zeta", "e", "a"), drift("alpha", "b", "c")],
                )
            ),
        )
        self.assertEqual(records[0]["body"], BODY_SORTED)

    def test_only_the_run_line_changes_between_otherwise_equal_runs(self):
        args = (
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[drift(".github/workflows/fullsend.yml")],
                )
            ),
        )
        first = report(*args, run_url=RUN)[0]["body"].splitlines()
        second = report(*args, run_url=OTHER_RUN)[0]["body"].splitlines()
        self.assertEqual(len(first), len(second))
        changed = [
            index
            for index, (before, after) in enumerate(zip(first, second))
            if before != after
        ]
        self.assertEqual(len(changed), 1)
        self.assertTrue(first[changed[0]].startswith("Observed by: "))


class ExpectedDriftTests(unittest.TestCase):
    """`expected_drift` maps a repository to the fields its reviewed file covers."""

    def record(self, drifts, issues=(), expected_drift=None, name="konflux-ci/one"):
        return report(
            manifest(name),
            payload(row(name, drifts=drifts)),
            issues=list(issues),
            expected_drift=expected_drift,
        )[0]

    def test_a_field_declared_expected_does_not_make_a_repo_drifted(self):
        self.assertEqual(
            self.record(
                [drift(".github/workflows/fullsend.yml", "x", "y")],
                expected_drift={
                    "konflux-ci/one": [".github/workflows/fullsend.yml"]
                },
            ),
            {
                "repo": "konflux-ci/one",
                "action": "none",
                "issue": None,
                "title": "fullsend drift: konflux-ci/one",
                "body": None,
            },
        )

    def test_all_expected_drift_closes_an_open_issue(self):
        self.assertEqual(
            self.record(
                [drift("event-poll", "active", "inactive")],
                issues=[issue(5, "konflux-ci/one", "open")],
                expected_drift={"konflux-ci/one": ["event-poll"]},
            ),
            {
                "repo": "konflux-ci/one",
                "action": "close",
                "issue": 5,
                "title": "fullsend drift: konflux-ci/one",
                "body": None,
            },
        )

    def test_all_expected_drift_does_not_reopen_a_closed_issue(self):
        self.assertEqual(
            self.record(
                [drift("event-poll", "active", "inactive")],
                issues=[issue(5, "konflux-ci/one", "closed")],
                expected_drift={"konflux-ci/one": ["event-poll"]},
            )["action"],
            "none",
        )

    def test_a_mixed_report_opens_with_only_the_unexpected_field(self):
        self.assertEqual(
            self.record(
                [
                    drift("event-poll", "active", "inactive"),
                    drift("slash-poll", "active", "inactive"),
                ],
                expected_drift={"konflux-ci/one": ["event-poll"]},
            ),
            {
                "repo": "konflux-ci/one",
                "action": "open",
                "issue": None,
                "title": "fullsend drift: konflux-ci/one",
                "body": BODY_MIXED,
            },
        )

    def test_a_mixed_report_updates_an_open_issue_with_only_the_unexpected_field(self):
        record = self.record(
            [
                drift("event-poll", "active", "inactive"),
                drift("slash-poll", "active", "inactive"),
            ],
            issues=[issue(7, "konflux-ci/one", "open")],
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )
        self.assertEqual(record["action"], "update")
        self.assertEqual(record["issue"], 7)
        self.assertEqual(record["body"], BODY_MIXED)

    def test_a_declaration_for_another_repository_does_not_suppress(self):
        record = self.record(
            [drift(".github/workflows/fullsend.yml")],
            expected_drift={
                "konflux-ci/two": [".github/workflows/fullsend.yml"]
            },
        )
        self.assertEqual(record["action"], "open")
        self.assertEqual(record["body"], BODY_ONE)

    def test_a_field_name_that_is_not_exact_still_reports(self):
        record = self.record(
            [drift(".github/workflows/fullsend.yml")],
            expected_drift={
                "konflux-ci/one": [".github/workflows/fullsend.yml.old"]
            },
        )
        self.assertEqual(record["action"], "open")
        self.assertEqual(record["body"], BODY_ONE)

    def test_a_repository_key_is_matched_case_insensitively(self):
        record = self.record(
            [drift("event-poll")],
            issues=[issue(5, "konflux-ci/one", "open")],
            expected_drift={"Konflux-CI/One": ["event-poll"]},
        )
        self.assertEqual(record["action"], "close")

    def test_a_declared_field_name_with_a_backtick_stays_a_code_span(self):
        record = self.record(
            [
                drift("a`b\nc", "x", "y"),
                drift("slash-poll", "active", "inactive"),
            ],
            expected_drift={"konflux-ci/one": ["a`b\nc"]},
        )
        self.assertEqual(record["body"], BODY_DECLARED_ESCAPED)

    def test_an_error_still_does_nothing_when_fields_are_declared(self):
        record = report(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    error="boom",
                    drifts=[drift("event-poll")],
                )
            ),
            issues=[issue(5, "konflux-ci/one", "open")],
            expected_drift={"konflux-ci/one": ["event-poll"]},
        )[0]
        self.assertEqual(record["action"], "none")


class OrderTests(unittest.TestCase):
    def test_records_are_sorted_by_repo_name(self):
        records = report(
            manifest("konflux-ci/zeta", "konflux-ci/alpha"),
            payload(row("konflux-ci/zeta"), row("konflux-ci/alpha")),
        )
        self.assertEqual(
            [record["repo"] for record in records],
            ["konflux-ci/alpha", "konflux-ci/zeta"],
        )


def run_cli(manifest_text, payload_text, issues, run_url=RUN):
    with tempfile.TemporaryDirectory() as tmp:
        manifest_path = os.path.join(tmp, "repos.yaml")
        payload_path = os.path.join(tmp, "status.json")
        issues_path = os.path.join(tmp, "issues.json")
        with open(manifest_path, "w", encoding="utf-8") as handle:
            handle.write(manifest_text)
        with open(payload_path, "w", encoding="utf-8") as handle:
            handle.write(payload_text)
        with open(issues_path, "w", encoding="utf-8") as handle:
            json.dump(issues, handle)
        return subprocess.run(
            [
                sys.executable,
                "-B",
                SCRIPT,
                "--manifest",
                manifest_path,
                "--json",
                payload_path,
                "--run-url",
                run_url,
                "--issues",
                issues_path,
            ],
            capture_output=True,
            text=True,
        )


class CliTests(unittest.TestCase):
    def test_the_cli_prints_the_records_and_exits_zero(self):
        out = run_cli(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[drift(".github/workflows/fullsend.yml")],
                )
            ),
            [],
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            json.loads(out.stdout),
            {
                "records": [
                    {
                        "repo": "konflux-ci/one",
                        "action": "open",
                        "issue": None,
                        "title": "fullsend drift: konflux-ci/one",
                        "body": BODY_ONE,
                    }
                ]
            },
        )

    def test_the_cli_exits_two_and_prints_nothing_for_a_bad_payload(self):
        out = run_cli(manifest("konflux-ci/one"), "{not json", [])
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("does not parse as JSON", out.stderr)

    def test_the_cli_exits_two_when_the_payload_omits_a_declared_repo(self):
        out = run_cli(
            manifest("konflux-ci/one", "konflux-ci/two"),
            payload(row("konflux-ci/one")),
            [],
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("does not mention", out.stderr)

    def test_the_cli_exits_two_for_an_issue_title_it_cannot_attribute(self):
        out = run_cli(
            manifest("konflux-ci/one"),
            payload(row("konflux-ci/one")),
            [{"number": 1, "title": "an unrelated issue", "state": "open"}],
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("not a fullsend drift title", out.stderr)


class IssueInputTests(unittest.TestCase):
    def test_an_issue_state_is_read_case_insensitively(self):
        # `gh issue list --json state` reports OPEN/CLOSED.
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one")),
                issues=[issue(5, "konflux-ci/one", "OPEN")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "close",
                    "issue": 5,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": None,
                }
            ],
        )


class BodyEscapingTests(unittest.TestCase):
    def test_a_whitespace_only_value_is_not_padded(self):
        records = report(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[drift(".github/workflows/fullsend.yml", " ", "y")],
                )
            ),
        )
        self.assertEqual(records[0]["body"], BODY_SPACE)

    def test_a_backtick_and_newline_stay_in_one_code_span(self):
        records = report(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[
                        drift(".github/workflows/fullsend.yml", "a`b\nc", "y")
                    ],
                )
            ),
        )
        self.assertEqual(records[0]["body"], BODY_ESCAPED)


class CannotCheckTests(unittest.TestCase):
    def test_duplicate_status_rows_cannot_be_checked(self):
        # The second row must not silently replace the first.
        with self.assertRaises(dr.CannotCheck) as raised:
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one"), row("konflux-ci/one")),
            )
        self.assertIn("more than once", str(raised.exception))

    def test_a_non_text_drift_value_cannot_be_checked(self):
        with self.assertRaises(dr.CannotCheck) as raised:
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        drifts=[{"field": "f", "expected": 1, "actual": "y"}],
                    )
                ),
            )
        self.assertIn("expected", str(raised.exception))

    def test_case_variant_status_rows_cannot_be_checked(self):
        with self.assertRaises(dr.CannotCheck) as raised:
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one"), row("Konflux-CI/One")),
            )
        self.assertIn("more than once", str(raised.exception))

    def test_case_variant_open_issues_cannot_be_checked(self):
        with self.assertRaises(dr.CannotCheck) as raised:
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one")),
                issues=[
                    issue(1, "konflux-ci/one", "open"),
                    issue(2, "Konflux-CI/One", "open"),
                ],
            )
        self.assertIn("more than one open", str(raised.exception))

    def test_more_than_one_open_issue_cannot_be_checked(self):
        with self.assertRaises(dr.CannotCheck) as raised:
            report(
                manifest("konflux-ci/one"),
                payload(row("konflux-ci/one")),
                issues=[
                    issue(1, "konflux-ci/one", "open"),
                    issue(2, "konflux-ci/one", "open"),
                ],
            )
        self.assertIn("more than one open", str(raised.exception))

    def test_the_cli_exits_two_for_duplicate_status_rows(self):
        out = run_cli(
            manifest("konflux-ci/one"),
            payload(row("konflux-ci/one"), row("konflux-ci/one")),
            [],
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("more than once", out.stderr)

    def test_the_cli_exits_two_for_a_non_text_drift_value(self):
        out = run_cli(
            manifest("konflux-ci/one"),
            payload(
                row(
                    "konflux-ci/one",
                    drifts=[{"field": "f", "expected": 1, "actual": "y"}],
                )
            ),
            [],
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("not text", out.stderr)


class CaseJoinTests(unittest.TestCase):
    def test_a_case_variant_issue_matches_the_payload_row(self):
        self.assertEqual(
            report(
                manifest("konflux-ci/one"),
                payload(
                    row(
                        "konflux-ci/one",
                        drifts=[drift(".github/workflows/fullsend.yml")],
                    )
                ),
                issues=[issue(7, "Konflux-CI/One", "open")],
            ),
            [
                {
                    "repo": "konflux-ci/one",
                    "action": "update",
                    "issue": 7,
                    "title": "fullsend drift: konflux-ci/one",
                    "body": BODY_ONE,
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
