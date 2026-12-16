"""Tests for the fleet review's pure seams: axis detection and classification.

`detect_axis` reads two parsed manifest sets and says whether the change moved
the CLI pin or the manifests. `classify` reads two render sets and returns a
per-repository verdict. Neither reaches a forge, the network, or a clone, so
the expected verdicts are written from KFLUXDP-1504's rules, not from running
the classifier again.
"""

import os
import sys
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import review  # noqa: E402

FLEET = "konflux-ci/repos.yaml"
TEAM = "konflux-ci/release-team/repos.yaml"
PIN = "v0.57.1"


def entry(name, roles=("triage",)):
    return {
        "name": name,
        "config": {"version": "1", "roles": list(roles)},
    }


def manifest(
    ref=PIN,
    *entries,
    mint_url="https://mint.fullsend.sh",
    inference=None,
):
    github = {
        "mint_url": mint_url,
        "fullsend_ref": ref,
        "repos": list(entries),
    }
    if inference is not None:
        github["inference"] = inference
    return {"version": 1, "github": github}


def docs(**manifests):
    return {name.replace("__", "/") + ".yaml": doc for name, doc in manifests.items()}


def render(ok=True, diff="", parsed=True, error="", removals=()):
    return review.RenderSet(
        parsed=parsed,
        ok=ok,
        files={"changed": diff} if diff else {},
        error=error,
        removals=removals,
    )


class AxisTests(unittest.TestCase):
    def test_the_same_pin_on_both_sides_is_a_config_change(self):
        self.assertEqual(
            review.detect_axis(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(fleet=manifest(PIN, entry("konflux-ci/a"), entry("konflux-ci/b"))),
            ),
            review.AXIS_CONFIG,
        )

    def test_a_moved_fullsend_ref_is_a_pin_bump(self):
        self.assertEqual(
            review.detect_axis(
                docs(fleet=manifest("v0.57.1", entry("konflux-ci/a"))),
                docs(fleet=manifest("v0.59.0", entry("konflux-ci/a"))),
            ),
            review.AXIS_PIN,
        )

    def test_a_new_manifest_at_the_same_pin_is_a_config_change(self):
        self.assertEqual(
            review.detect_axis(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(
                    fleet=manifest(PIN, entry("konflux-ci/a")),
                    team=manifest(PIN, entry("konflux-ci/b")),
                ),
            ),
            review.AXIS_CONFIG,
        )

    def test_a_new_manifest_at_another_pin_moves_the_pin(self):
        self.assertEqual(
            review.detect_axis(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(
                    fleet=manifest(PIN, entry("konflux-ci/a")),
                    team=manifest("v0.59.0", entry("konflux-ci/b")),
                ),
            ),
            review.AXIS_PIN,
        )

    def test_a_manifest_without_a_pin_is_cannot_review(self):
        with self.assertRaises(review.CannotReview):
            review.detect_axis(
                docs(fleet={"version": 1, "github": {"repos": []}}),
                docs(fleet=manifest(PIN)),
            )


class ClassifyTests(unittest.TestCase):
    def test_equal_render_sets_are_same(self):
        verdict = review.classify(
            review.AXIS_CONFIG, render(diff=""), render(diff="")
        )
        self.assertEqual(verdict.verdict, review.VERDICT_SAME)
        self.assertIsNone(verdict.extra)
        self.assertFalse(verdict.needs_newer_ref)

    def test_equal_nonempty_render_sets_are_same(self):
        diff = "== .fullsend/config.yaml\n--- a\n+++ b\n"
        verdict = review.classify(
            review.AXIS_CONFIG, render(diff=diff), render(diff=diff)
        )
        self.assertEqual(verdict.verdict, review.VERDICT_SAME)

    def test_different_planned_removals_are_changes(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(removals=("a.yml",)),
            render(removals=("b.yml",)),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CHANGES)
        self.assertIn("remove:a.yml", verdict.detail)
        self.assertIn("remove:b.yml", verdict.detail)

    def test_equal_planned_removals_are_same(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(removals=("a.yml",)),
            render(removals=("a.yml",)),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_SAME)

    def test_different_render_sets_are_changes(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(diff="== a\n"),
            render(diff="== b\n"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CHANGES)

    def test_a_head_that_does_not_render_breaks(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(diff=""),
            render(ok=False, error="render failed"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_BREAKS)
        self.assertIn("render failed", verdict.detail)

    def test_the_new_cli_failing_is_a_regression(self):
        verdict = review.classify(
            review.AXIS_PIN,
            render(ok=True),
            render(ok=False, error="unknown field"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_BREAKS)
        self.assertEqual(verdict.extra, review.EXTRA_REGRESSION)

    def test_the_new_cli_rendering_where_the_old_one_failed_is_repaired(self):
        verdict = review.classify(
            review.AXIS_PIN,
            render(ok=False, error="unknown field"),
            render(ok=True, diff="== a\n"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CHANGES)
        self.assertEqual(verdict.extra, review.EXTRA_REPAIRED)

    def test_both_clis_failing_is_both_fail(self):
        verdict = review.classify(
            review.AXIS_PIN,
            render(ok=False),
            render(ok=False),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_BREAKS)
        self.assertEqual(verdict.extra, review.EXTRA_BOTH_FAIL)

    def test_the_config_axis_does_not_carry_a_pin_verdict(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(ok=False),
            render(ok=True),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CHANGES)
        self.assertIsNone(verdict.extra)

    def test_a_head_break_is_not_hidden_by_an_unchecked_base(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            review.RenderSet(
                parsed=False,
                ok=False,
                files={},
                error="pins could not check",
                checked=False,
            ),
            render(ok=False, error="unknown field"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_BREAKS)
        self.assertIsNone(verdict.extra)
        self.assertIn("unknown field", verdict.detail)
        self.assertIn("base side could not be checked", verdict.detail)
        self.assertFalse(verdict.needs_newer_ref)

    def test_a_config_typo_is_not_a_newer_ref_caveat(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(parsed=True),
            render(parsed=False, ok=False, error="unknown field"),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_BREAKS)
        self.assertFalse(verdict.needs_newer_ref)

    def test_a_pin_bump_whose_config_only_parses_above_our_pin_caveats(self):
        verdict = review.classify(
            review.AXIS_PIN,
            render(parsed=False, ok=False, error="unknown field"),
            render(parsed=True, ok=True, diff="== a\n"),
        )
        self.assertTrue(verdict.needs_newer_ref)
        self.assertEqual(verdict.extra, review.EXTRA_REPAIRED)

    def test_a_clean_pin_bump_does_not_caveat(self):
        verdict = review.classify(
            review.AXIS_PIN,
            render(parsed=True),
            render(parsed=True, diff="== a\n"),
        )
        self.assertFalse(verdict.needs_newer_ref)


class ScopeTests(unittest.TestCase):
    def touched(self, base, head):
        return {
            item.name: item
            for item in review.touched(base, head)
        }

    def test_a_changed_entry_touches_that_repository(self):
        items = self.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"), entry("konflux-ci/b"))),
            docs(
                fleet=manifest(
                    PIN,
                    entry("konflux-ci/a"),
                    entry("konflux-ci/b", roles=("triage", "coder")),
                )
            ),
        )
        self.assertEqual(sorted(items), ["konflux-ci/b"])
        self.assertEqual(items["konflux-ci/b"].change, "updated")

    def test_a_pin_only_change_touches_every_repository_in_its_manifest(self):
        items = self.touched(
            docs(
                fleet=manifest(
                    "v0.57.1", entry("konflux-ci/a"), entry("konflux-ci/b")
                )
            ),
            docs(
                fleet=manifest(
                    "v0.59.0", entry("konflux-ci/a"), entry("konflux-ci/b")
                )
            ),
        )
        self.assertEqual(sorted(items), ["konflux-ci/a", "konflux-ci/b"])
        self.assertTrue(all(item.change == "settings" for item in items.values()))

    def test_a_pin_change_in_one_manifest_leaves_another_manifest_alone(self):
        items = self.touched(
            docs(
                fleet=manifest("v0.57.1", entry("konflux-ci/a")),
                team=manifest("v0.57.1", entry("konflux-ci/b")),
            ),
            docs(
                fleet=manifest("v0.59.0", entry("konflux-ci/a")),
                team=manifest("v0.57.1", entry("konflux-ci/b")),
            ),
        )
        self.assertEqual(sorted(items), ["konflux-ci/a"])

    def test_an_added_repository_is_touched_once(self):
        items = self.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"), entry("konflux-ci/b"))),
        )
        self.assertEqual(items["konflux-ci/b"].change, "added")
        self.assertIsNone(items["konflux-ci/b"].manifest_before)

    def test_a_removed_repository_is_touched_once(self):
        items = self.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"), entry("konflux-ci/b"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
        )
        self.assertEqual(items["konflux-ci/b"].change, "removed")
        self.assertIsNone(items["konflux-ci/b"].manifest)

    def policy(self, runs_on):
        return (
            "version: 1\nrepos:\n"
            "  - name: konflux-ci/a\n"
            "    file: .github/workflows/fullsend.yaml\n"
            f"    runs_on: {runs_on}\n"
        )

    def test_a_policy_only_change_touches_its_repository(self):
        items = {
            item.name: item
            for item in review.touched(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                {FLEET: self.policy("ubuntu-24.04")},
                {FLEET: self.policy("ubuntu-26.04")},
            )
        }
        self.assertEqual(sorted(items), ["konflux-ci/a"])
        self.assertEqual(items["konflux-ci/a"].change, "policy")

    def test_a_comment_only_policy_change_is_not_a_touch(self):
        items = review.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            {FLEET: "# old\n" + self.policy("ubuntu-24.04")},
            {FLEET: "# new\n" + self.policy("ubuntu-24.04")},
        )
        self.assertEqual(items, [])

    def policy_two(self, first, second):
        return (
            "version: 1\nrepos:\n"
            "  - name: konflux-ci/a\n"
            "    file: .github/workflows/fullsend.yaml\n"
            f"    runs_on: {first}\n"
            "  - name: konflux-ci/a\n"
            "    file: .github/workflows/prioritize.yml\n"
            f"    runner_image: {second}\n"
        )

    def test_a_change_to_the_first_of_two_policy_entries_is_a_touch(self):
        items = review.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            {FLEET: self.policy_two("ubuntu-24.04", "ubuntu-24.04")},
            {FLEET: self.policy_two("ubuntu-26.04", "ubuntu-24.04")},
        )
        self.assertEqual([item.name for item in items], ["konflux-ci/a"])
        self.assertEqual(items[0].change, "policy")

    def test_a_change_to_the_second_of_two_policy_entries_is_a_touch(self):
        items = review.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            {FLEET: self.policy_two("ubuntu-24.04", "ubuntu-24.04")},
            {FLEET: self.policy_two("ubuntu-24.04", "ubuntu-26.04")},
        )
        self.assertEqual([item.name for item in items], ["konflux-ci/a"])
        self.assertEqual(items[0].change, "policy")

    def test_two_changed_entries_for_one_repository_are_one_touch(self):
        items = review.touched(
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
            {FLEET: self.policy_two("ubuntu-24.04", "ubuntu-24.04")},
            {FLEET: self.policy_two("ubuntu-26.04", "ubuntu-26.04")},
        )
        self.assertEqual([item.name for item in items], ["konflux-ci/a"])

    def test_a_policy_entry_for_an_undeclared_repository_is_cannot_review(self):
        policy = (
            "version: 1\nrepos:\n"
            "  - name: konflux-ci/missing\n"
            "    file: .github/workflows/fullsend.yaml\n"
            "    runs_on: ubuntu-24.04\n"
        )
        with self.assertRaises(review.CannotReview):
            review.touched(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                {FLEET: self.policy("ubuntu-24.04")},
                {FLEET: policy},
            )

    def test_a_pin_only_change_has_no_other_settings_change(self):
        self.assertFalse(
            review.other_settings_changed(
                docs(fleet=manifest("v0.57.1", entry("konflux-ci/a"))),
                docs(fleet=manifest("v0.59.0", entry("konflux-ci/a"))),
            )
        )

    def test_a_mint_url_change_is_another_settings_change(self):
        self.assertTrue(
            review.other_settings_changed(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(
                    fleet=manifest(
                        PIN,
                        entry("konflux-ci/a"),
                        mint_url="https://mint.example",
                    )
                ),
            )
        )

    def test_an_inference_change_is_another_settings_change(self):
        self.assertTrue(
            review.other_settings_changed(
                docs(fleet=manifest(PIN, entry("konflux-ci/a"))),
                docs(
                    fleet=manifest(
                        PIN,
                        entry("konflux-ci/a"),
                        inference={"auth": "vertex-wif"},
                    )
                ),
            )
        )




class ReportTests(unittest.TestCase):
    def report(self, axis):
        touch = review.Touch("konflux-ci/a", "updated", FLEET, FLEET)
        verdict = review.classify(
            axis,
            render(parsed=True, ok=True, diff=""),
            render(parsed=True, ok=True, diff=""),
        )
        return review.build_report(
            "origin/main", "HEAD", axis, "v0.57.1", "v0.59.0", [(touch, verdict)]
        )

    def test_the_markdown_names_the_pin_axis(self):
        text = review.to_markdown(self.report(review.AXIS_PIN))
        self.assertIn("Axis: pin", text)
        self.assertIn("v0.57.1 -> v0.59.0", text)

    def test_the_markdown_names_the_config_axis(self):
        text = review.to_markdown(self.report(review.AXIS_CONFIG))
        self.assertIn("Axis: config", text)
        self.assertIn("pin v0.57.1", text)

    def test_an_unchanged_report_exits_zero_and_a_change_exits_one(self):
        same = self.report(review.AXIS_CONFIG)
        self.assertEqual(review.exit_status(same), 0)
        touch = review.Touch("konflux-ci/a", "updated", FLEET, FLEET)
        changed = review.build_report(
            "origin/main",
            "HEAD",
            review.AXIS_CONFIG,
            "v0.57.1",
            "v0.57.1",
            [
                (
                    touch,
                    review.classify(
                        review.AXIS_CONFIG,
                        render(diff=""),
                        render(diff="== a\n"),
                    ),
                )
            ],
        )
        self.assertEqual(review.exit_status(changed), 1)

    def test_report_notes_are_stated_in_markdown_and_json(self):
        report = review.build_report(
            "origin/main",
            "HEAD",
            review.AXIS_PIN,
            "v0.57.1",
            "v0.59.0",
            [],
            ["the range also edits declarations"],
        )
        self.assertIn(
            "the range also edits declarations", review.to_markdown(report)
        )
        self.assertIn(
            "the range also edits declarations", review.to_json(report)
        )

    def test_a_multiline_error_does_not_break_the_table(self):
        touch = review.Touch("konflux-ci/a", "updated", FLEET, FLEET)
        report = review.build_report(
            "origin/main",
            "HEAD",
            review.AXIS_CONFIG,
            "v0.57.1",
            "v0.57.1",
            [
                (
                    touch,
                    review.RepoVerdict(
                        review.VERDICT_BREAKS,
                        None,
                        False,
                        "line one\nline two | x",
                    ),
                )
            ],
        )
        text = review.to_markdown(report)
        self.assertIn(
            "| konflux-ci/a | updated | breaks | line one line two \\| x |",
            text,
        )

    def test_an_empty_scope_is_stated_rather_than_omitted(self):
        empty = review.build_report(
            "origin/main", "HEAD", review.AXIS_CONFIG, "v0.57.1", "v0.57.1", []
        )
        self.assertIn("No repositories are touched", review.to_markdown(empty))


class DetailTests(unittest.TestCase):
    def test_the_detail_names_only_files_that_differ_between_the_sides(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            review.RenderSet(True, True, {"same.txt": "x", "left.txt": "a"}),
            review.RenderSet(True, True, {"same.txt": "x", "right.txt": "b"}),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CHANGES)
        self.assertIn("left.txt", verdict.detail)
        self.assertIn("right.txt", verdict.detail)
        self.assertNotIn("same.txt", verdict.detail)

    def test_equal_file_maps_are_same_whatever_their_order(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            review.RenderSet(True, True, {"a": "1", "b": "2"}),
            review.RenderSet(True, True, {"b": "2", "a": "1"}),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_SAME)

    def test_a_side_that_could_not_be_checked_is_not_a_breaks_verdict(self):
        verdict = review.classify(
            review.AXIS_CONFIG,
            render(),
            review.RenderSet(
                parsed=False,
                ok=False,
                files={},
                error="cannot clone: network unreachable",
                checked=False,
            ),
        )
        self.assertEqual(verdict.verdict, review.VERDICT_CANNOT_CHECK)
        self.assertFalse(verdict.needs_newer_ref)
        self.assertIn("cannot clone", verdict.detail)

    def test_a_cannot_check_report_exits_two(self):
        touch = review.Touch("konflux-ci/a", "updated", FLEET, FLEET)
        report = review.build_report(
            "origin/main",
            "HEAD",
            review.AXIS_CONFIG,
            "v0.57.1",
            "v0.57.1",
            [
                (
                    touch,
                    review.RepoVerdict(
                        review.VERDICT_CANNOT_CHECK, None, False, "cannot clone"
                    ),
                )
            ],
        )
        self.assertEqual(review.exit_status(report), 2)
        self.assertEqual(report["summary"][review.VERDICT_CANNOT_CHECK], 1)


if __name__ == "__main__":
    unittest.main()
