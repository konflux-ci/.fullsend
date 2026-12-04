"""Tests for the apply planner: which repositories a manifest change touches.

Every case builds two revisions in a temporary directory, so the planner is
seen exactly as the apply job sees it: two checked-out trees, no git, no
network, nothing written into the repository.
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

import plan_apply as pa  # noqa: E402

SCRIPT = os.path.join(HACK, "plan_apply.py")
ROOT = os.path.dirname(HACK)

FLEET = "konflux-ci/repos.yaml"
TEAM = "konflux-ci/release-team/repos.yaml"
THIRD = "konflux-ci/other-team/repos.yaml"


def entry(name, ref="v0.57.1", roles=("fullsend", "triage")):
    return {
        "name": name,
        "fullsend_ref": ref,
        "config": {
            "version": "1",
            "tracker": {"github": {"allowed_targets": {"repos": [name]}}},
            "roles": list(roles),
        },
    }


def manifest(*entries, fullsend_ref="v0.57.1"):
    doc = {
        "version": 1,
        "github": {
            "mint_url": "https://mint.fullsend.sh",
            "fullsend_ref": fullsend_ref,
            "repos": list(entries),
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def write_tree(root, files):
    os.makedirs(root, exist_ok=True)
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)


def plan(base_files, head_files):
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, "base")
        head = os.path.join(tmp, "head")
        write_tree(base, base_files)
        write_tree(head, head_files)
        return pa.plan_repositories(
            pa.load_revision(base, "base"), pa.load_revision(head, "head")
        )


def by_name(records):
    return {record["name"]: record for record in records}


class AddedAndRemovedTests(unittest.TestCase):
    def test_an_added_entry_is_one_added_record(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
        )
        self.assertEqual(
            records,
            [
                {
                    "name": "konflux-ci/b",
                    "change": "added",
                    "manifest": FLEET,
                    "manifest_before": None,
                }
            ],
        )

    def test_a_removed_entry_is_one_removed_record(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
            {FLEET: manifest(entry("konflux-ci/a"))},
        )
        self.assertEqual(
            records,
            [
                {
                    "name": "konflux-ci/b",
                    "change": "removed",
                    "manifest": None,
                    "manifest_before": FLEET,
                }
            ],
        )

    def test_records_are_sorted_by_name(self):
        records = plan(
            {TEAM: manifest()},
            {
                FLEET: manifest(entry("konflux-ci/zeta")),
                TEAM: manifest(entry("konflux-ci/alpha")),
            },
        )
        self.assertEqual(
            [record["name"] for record in records],
            ["konflux-ci/alpha", "konflux-ci/zeta"],
        )


class MoveTests(unittest.TestCase):
    def test_a_move_from_fleet_to_team_is_one_change(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
        )
        self.assertEqual(
            records,
            [
                {
                    "name": "konflux-ci/b",
                    "change": "moved",
                    "manifest": TEAM,
                    "manifest_before": FLEET,
                }
            ],
        )

    def test_a_move_from_team_to_fleet_is_one_change(self):
        records = plan(
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["change"], "moved")
        self.assertEqual(records[0]["manifest_before"], TEAM)
        self.assertEqual(records[0]["manifest"], FLEET)

    def test_a_move_with_a_changed_field_stays_one_record(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/b"))},
            {TEAM: manifest(entry("konflux-ci/b", roles=("fullsend",)))},
        )
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["change"], "moved")
        self.assertEqual(record["fields"], ["config.roles"])
        self.assertFalse(record["repaired_only"])


class ManifestFileTests(unittest.TestCase):
    def test_a_move_into_a_manifest_that_did_not_exist_is_still_a_move(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
            {TEAM: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
        )
        self.assertEqual(
            [(record["name"], record["change"]) for record in records],
            [("konflux-ci/a", "moved"), ("konflux-ci/b", "moved")],
        )

    def test_a_new_manifest_lists_every_entry_as_added(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b"), entry("konflux-ci/c")),
            },
        )
        planned = [
            (record["name"], record["change"], record["manifest"])
            for record in records
        ]
        self.assertEqual(
            planned,
            [("konflux-ci/b", "added", TEAM), ("konflux-ci/c", "added", TEAM)],
        )

    def test_a_deleted_manifest_lists_every_entry_as_removed(self):
        records = plan(
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
            {FLEET: manifest(entry("konflux-ci/a"))},
        )
        self.assertEqual(
            [(record["name"], record["change"]) for record in records],
            [("konflux-ci/b", "removed")],
        )
        self.assertTrue(pa.summarize(records).endswith("0 to install"))

    def test_a_manifest_at_any_path_is_read(self):
        records = plan(
            {
                FLEET: manifest(entry("konflux-ci/a")),
                THIRD: manifest(entry("konflux-ci/b")),
            },
            {FLEET: manifest(entry("konflux-ci/a"))},
        )
        self.assertEqual(
            by_name(records)["konflux-ci/b"]["manifest_before"], THIRD
        )


class UnchangedTests(unittest.TestCase):
    def test_a_comment_and_formatting_edit_changes_nothing(self):
        base = (
            "# Generated by fullsend.\n"
            "version: 1\n"
            "github:\n"
            "    mint_url: https://mint.fullsend.sh\n"
            "    fullsend_ref: v0.57.1\n"
            "    repos:\n"
            "        - name: konflux-ci/a\n"
            "          fullsend_ref: v0.57.1\n"
            "          config:\n"
            "              version: '1'\n"
            "              tracker:\n"
            "                  github:\n"
            "                      allowed_targets:\n"
            "                          repos: [konflux-ci/a]\n"
            "              roles: [fullsend, triage]\n"
        )
        head = (
            "# A comment edit, reordered keys and new quoting.\n"
            "\n"
            "version: 1\n"
            "github:\n"
            "    repos:\n"
            '        - config: {tracker: {github: {allowed_targets: '
            '{repos: ["konflux-ci/a"]}}},'
            ' version: "1", roles: [fullsend, triage]}\n'
            '          fullsend_ref: "v0.57.1"\n'
            '          name: "konflux-ci/a"\n'
            "    fullsend_ref: v0.57.1\n"
            "    mint_url: https://mint.fullsend.sh\n"
        )
        records = plan({FLEET: base}, {FLEET: head})
        self.assertEqual(records, [])
        self.assertEqual(
            pa.summarize(records), "no repository changes; nothing to install"
        )


class FieldTests(unittest.TestCase):
    def test_a_manifest_level_change_is_not_a_repository_change(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a"), fullsend_ref="v0.56.1")},
            {FLEET: manifest(entry("konflux-ci/a"), fullsend_ref="v0.57.1")},
        )
        self.assertEqual(records, [])

    def test_a_repaired_field_change_is_flagged_as_repaired(self):
        records = plan(
            {FLEET: manifest(entry("konflux-ci/a", ref="v0.56.1"))},
            {FLEET: manifest(entry("konflux-ci/a", ref="v0.57.1"))},
        )
        self.assertEqual(
            records,
            [
                {
                    "name": "konflux-ci/a",
                    "change": "updated",
                    "manifest": FLEET,
                    "manifest_before": FLEET,
                    "fields": ["fullsend_ref"],
                    "repaired_only": True,
                }
            ],
        )

    def test_a_change_under_a_repaired_field_is_flagged_as_repaired(self):
        base = entry("konflux-ci/a")
        head = entry("konflux-ci/a")
        head["config"]["tracker"]["github"]["allowed_targets"]["repos"].append(
            "fullsend-ai/fullsend"
        )
        records = plan({FLEET: manifest(base)}, {FLEET: manifest(head)})
        record = by_name(records)["konflux-ci/a"]
        self.assertEqual(
            record["fields"], ["config.tracker.github.allowed_targets.repos"]
        )
        self.assertTrue(record["repaired_only"])

    def test_a_declared_field_change_is_not_flagged_as_repaired(self):
        record = by_name(
            plan(
                {FLEET: manifest(entry("konflux-ci/a"))},
                {FLEET: manifest(entry("konflux-ci/a", roles=("fullsend",)))},
            )
        )["konflux-ci/a"]
        self.assertEqual(record["fields"], ["config.roles"])
        self.assertFalse(record["repaired_only"])

    def test_a_change_of_both_kinds_lists_every_field(self):
        record = by_name(
            plan(
                {FLEET: manifest(entry("konflux-ci/a", ref="v0.56.1"))},
                {FLEET: manifest(entry("konflux-ci/a", roles=("fullsend",)))},
            )
        )["konflux-ci/a"]
        self.assertEqual(record["fields"], ["config.roles", "fullsend_ref"])
        self.assertFalse(record["repaired_only"])


class SummaryTests(unittest.TestCase):
    def test_the_summary_counts_each_change_and_the_installs(self):
        records = plan(
            {
                FLEET: manifest(
                    entry("konflux-ci/a", ref="v0.56.1"), entry("konflux-ci/b")
                ),
                TEAM: manifest(entry("konflux-ci/c")),
            },
            {
                FLEET: manifest(
                    entry("konflux-ci/a", ref="v0.57.1"), entry("konflux-ci/d")
                ),
                TEAM: manifest(entry("konflux-ci/b")),
            },
        )
        self.assertEqual(
            pa.summarize(records),
            "4 repositories: 1 added, 1 updated, 1 moved, 1 removed; "
            "3 to install",
        )

    def test_one_repository_is_not_a_plural(self):
        records = plan(
            {TEAM: manifest()}, {FLEET: manifest(entry("konflux-ci/a"))}
        )
        self.assertEqual(
            pa.summarize(records), "1 repository: 1 added; 1 to install"
        )


class CannotPlanTests(unittest.TestCase):
    def test_a_duplicate_declaration_cannot_be_planned(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(
                tmp,
                {
                    FLEET: manifest(entry("konflux-ci/a")),
                    TEAM: manifest(entry("konflux-ci/a")),
                },
            )
            with self.assertRaises(pa.CannotPlan):
                pa.load_revision(tmp, "head")

    def test_a_manifest_that_does_not_parse_cannot_be_planned(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {FLEET: "github: [\n"})
            with self.assertRaises(pa.CannotPlan):
                pa.load_revision(tmp, "head")

    def test_an_entry_without_a_name_cannot_be_planned(self):
        text = manifest(entry("konflux-ci/a")).replace(
            "name: konflux-ci/a", "ref: konflux-ci/a"
        )
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {FLEET: text})
            with self.assertRaises(pa.CannotPlan):
                pa.load_revision(tmp, "head")

    def test_a_missing_directory_cannot_be_planned(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pa.CannotPlan):
                pa.load_revision(os.path.join(tmp, "absent"), "base")

    def test_a_revision_with_no_manifest_cannot_be_planned(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pa.CannotPlan):
                pa.load_revision(tmp, "base")


class CliTests(unittest.TestCase):
    def run_cli(self, base_files, head_files):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "base")
            head = os.path.join(tmp, "head")
            write_tree(base, base_files)
            write_tree(head, head_files)
            return subprocess.run(
                [sys.executable, "-B", SCRIPT, base, head],
                capture_output=True,
                text=True,
            )

    def test_the_cli_prints_the_plan_and_exits_zero(self):
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        plan_doc = json.loads(out.stdout)
        self.assertEqual(
            plan_doc["summary"], "1 repository: 1 added; 1 to install"
        )
        self.assertEqual(plan_doc["repositories"][0]["manifest"], TEAM)

    def test_the_cli_exits_two_and_prints_nothing_when_it_cannot_plan(self):
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/a")),
            },
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("declared twice", out.stderr)

    def test_the_planner_reads_this_repositorys_own_manifests(self):
        manifests = os.path.join(ROOT, "manifests")
        out = subprocess.run(
            [sys.executable, "-B", SCRIPT, manifests, manifests],
            capture_output=True,
            text=True,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            json.loads(out.stdout),
            {
                "repositories": [],
                "summary": "no repository changes; nothing to install",
            },
        )


if __name__ == "__main__":
    unittest.main()
