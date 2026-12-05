"""Tests for the apply planner: which repositories a manifest change touches.

Two seams: `build_plan`, which takes the two parsed manifest sets, and the
command line, which takes two checked-out revisions. Revisions are written
as text, the way a pull request edits them; the expected plans are the
ticket's rules written out, not a copy of the planner's own output.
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


def entry(name, roles=("fullsend", "triage"), project=None):
    return {
        "name": name,
        "config": {
            "version": "1",
            "tracker": {"github": {"allowed_targets": {"repos": [name]}}},
            "inference": {"project": project or name},
            "roles": list(roles),
        },
    }


MINT = "https://mint.fullsend.sh"


def manifest(*entries, forge="github", fullsend_ref="v0.57.1", mint_url=MINT):
    doc = {
        "version": 1,
        forge: {
            "mint_url": mint_url,
            "fullsend_ref": fullsend_ref,
            "repos": list(entries),
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def parsed(files):
    return {rel: yaml.safe_load(text) for rel, text in files.items()}


def plan(base_files, head_files):
    return pa.build_plan(parsed(base_files), parsed(head_files))


def records(base_files, head_files):
    return plan(base_files, head_files)["repositories"]


def by_name(all_records):
    return {record["name"]: record for record in all_records}


def write_tree(root, files):
    os.makedirs(root, exist_ok=True)
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if isinstance(text, bytes):
            with open(path, "wb") as fh:
                fh.write(text)
        else:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)


class AddedAndRemovedTests(unittest.TestCase):
    def test_an_added_entry_is_one_added_record(self):
        self.assertEqual(
            records(
                {FLEET: manifest(entry("konflux-ci/a"))},
                {
                    FLEET: manifest(
                        entry("konflux-ci/a"), entry("konflux-ci/b")
                    )
                },
            ),
            [
                {
                    "name": "konflux-ci/b",
                    "change": "added",
                    "manifest": FLEET,
                    "manifest_before": None,
                    "install": True,
                }
            ],
        )

    def test_a_removed_entry_is_one_removed_record(self):
        self.assertEqual(
            records(
                {
                    FLEET: manifest(
                        entry("konflux-ci/a"), entry("konflux-ci/b")
                    )
                },
                {FLEET: manifest(entry("konflux-ci/a"))},
            ),
            [
                {
                    "name": "konflux-ci/b",
                    "change": "removed",
                    "manifest": None,
                    "manifest_before": FLEET,
                    "install": False,
                }
            ],
        )

    def test_records_are_sorted_by_name(self):
        self.assertEqual(
            [
                record["name"]
                for record in records(
                    {TEAM: manifest()},
                    {
                        FLEET: manifest(entry("konflux-ci/zeta")),
                        TEAM: manifest(entry("konflux-ci/alpha")),
                    },
                )
            ],
            ["konflux-ci/alpha", "konflux-ci/zeta"],
        )


class MoveTests(unittest.TestCase):
    def test_a_move_from_fleet_to_team_is_one_change(self):
        self.assertEqual(
            records(
                {
                    FLEET: manifest(
                        entry("konflux-ci/a"), entry("konflux-ci/b")
                    )
                },
                {
                    FLEET: manifest(entry("konflux-ci/a")),
                    TEAM: manifest(entry("konflux-ci/b")),
                },
            ),
            [
                {
                    "name": "konflux-ci/b",
                    "change": "moved",
                    "manifest": TEAM,
                    "manifest_before": FLEET,
                    "install": False,
                }
            ],
        )

    def test_a_move_from_team_to_fleet_is_one_change(self):
        all_records = records(
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
            {FLEET: manifest(entry("konflux-ci/a"), entry("konflux-ci/b"))},
        )
        self.assertEqual(len(all_records), 1)
        self.assertEqual(all_records[0]["change"], "moved")
        self.assertEqual(all_records[0]["manifest_before"], TEAM)
        self.assertEqual(all_records[0]["manifest"], FLEET)
        self.assertFalse(all_records[0]["install"])

    def test_a_pure_move_is_not_installed(self):
        self.assertEqual(
            plan(
                {FLEET: manifest(entry("konflux-ci/b"))},
                {TEAM: manifest(entry("konflux-ci/b"))},
            )["summary"],
            "1 repository: 1 moved; 0 to install",
        )

    def test_a_move_onto_a_differently_pinned_manifest_is_installed(self):
        all_records = records(
            {FLEET: manifest(entry("konflux-ci/b")), TEAM: manifest()},
            {
                FLEET: manifest(),
                TEAM: manifest(entry("konflux-ci/b"), fullsend_ref="v0.58.0"),
            },
        )
        self.assertEqual(len(all_records), 1)
        self.assertEqual(all_records[0]["change"], "moved")
        self.assertTrue(all_records[0]["install"])

    def test_a_move_onto_a_manifest_with_another_mint_url_is_installed(self):
        all_records = records(
            {FLEET: manifest(entry("konflux-ci/b")), TEAM: manifest()},
            {
                FLEET: manifest(),
                TEAM: manifest(
                    entry("konflux-ci/b"), mint_url="https://mint.example"
                ),
            },
        )
        self.assertEqual(len(all_records), 1)
        self.assertTrue(all_records[0]["install"])

    def test_a_move_across_forges_is_installed(self):
        all_records = records(
            {
                FLEET: manifest(entry("konflux-ci/b")),
                TEAM: manifest(forge="gitlab"),
            },
            {
                FLEET: manifest(),
                TEAM: manifest(entry("konflux-ci/b"), forge="gitlab"),
            },
        )
        self.assertEqual(len(all_records), 1)
        self.assertTrue(all_records[0]["install"])

    def test_a_move_with_a_changed_field_is_installed_once(self):
        all_records = records(
            {FLEET: manifest(entry("konflux-ci/b"))},
            {TEAM: manifest(entry("konflux-ci/b", roles=("fullsend",)))},
        )
        self.assertEqual(len(all_records), 1)
        self.assertEqual(all_records[0]["change"], "moved")
        self.assertEqual(all_records[0]["fields"], ["config.roles"])
        self.assertFalse(all_records[0]["repaired_only"])
        self.assertTrue(all_records[0]["install"])


class ManifestFileTests(unittest.TestCase):
    def test_a_move_into_a_manifest_that_did_not_exist_is_still_a_move(self):
        self.assertEqual(
            [
                (record["name"], record["change"])
                for record in records(
                    {
                        FLEET: manifest(
                            entry("konflux-ci/a"), entry("konflux-ci/b")
                        )
                    },
                    {
                        TEAM: manifest(
                            entry("konflux-ci/a"), entry("konflux-ci/b")
                        )
                    },
                )
            ],
            [("konflux-ci/a", "moved"), ("konflux-ci/b", "moved")],
        )

    def test_a_new_manifest_lists_every_entry_as_added(self):
        self.assertEqual(
            [
                (record["name"], record["change"], record["manifest"])
                for record in records(
                    {FLEET: manifest(entry("konflux-ci/a"))},
                    {
                        FLEET: manifest(entry("konflux-ci/a")),
                        TEAM: manifest(
                            entry("konflux-ci/b"), entry("konflux-ci/c")
                        ),
                    },
                )
            ],
            [("konflux-ci/b", "added", TEAM), ("konflux-ci/c", "added", TEAM)],
        )

    def test_a_deleted_manifest_is_removed_and_installs_nothing(self):
        planned = plan(
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/b")),
            },
            {FLEET: manifest(entry("konflux-ci/a"))},
        )
        self.assertEqual(
            [
                (record["name"], record["change"])
                for record in planned["repositories"]
            ],
            [("konflux-ci/b", "removed")],
        )
        self.assertTrue(planned["summary"].endswith("0 to install"))

    def test_a_manifest_may_declare_a_gitlab_repository(self):
        gitlab = yaml.safe_dump(
            {"version": 1, "gitlab": {"repos": [{"name": "group/project"}]}},
            sort_keys=False,
        )
        self.assertEqual(
            [
                (record["name"], record["change"])
                for record in records(
                    {FLEET: manifest()},
                    {"konflux-ci/gitlab/repos.yaml": gitlab},
                )
            ],
            [("group/project", "added")],
        )

    def test_a_manifest_at_any_path_is_read(self):
        self.assertEqual(
            by_name(
                records(
                    {
                        FLEET: manifest(entry("konflux-ci/a")),
                        THIRD: manifest(entry("konflux-ci/b")),
                    },
                    {FLEET: manifest(entry("konflux-ci/a"))},
                )
            )["konflux-ci/b"]["manifest_before"],
            THIRD,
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
            "          config:\n"
            "              version: '1'\n"
            "              tracker:\n"
            "                  github:\n"
            "                      allowed_targets:\n"
            "                          repos: [konflux-ci/a]\n"
            "              inference: {project: konflux-ci/a}\n"
            "              roles: [fullsend, triage]\n"
        )
        head = (
            "# A comment edit, reordered keys and new quoting.\n"
            "\n"
            "version: 1\n"
            "github:\n"
            "    repos:\n"
            "        - config: {tracker: {github: {allowed_targets: "
            '{repos: ["konflux-ci/a"]}}}, '
            'inference: {project: "konflux-ci/a"}, '
            'version: "1", roles: [fullsend, triage]}\n'
            '          name: "konflux-ci/a"\n'
            "    fullsend_ref: v0.57.1\n"
            "    mint_url: https://mint.fullsend.sh\n"
        )
        self.assertEqual(
            plan({FLEET: base}, {FLEET: head}),
            {
                "repositories": [],
                "summary": "no repository changes; nothing to install",
            },
        )


class FieldTests(unittest.TestCase):
    def test_a_repaired_block_change_is_flagged_as_repaired(self):
        base = entry("konflux-ci/a")
        head = entry("konflux-ci/a")
        head["config"]["tracker"]["github"]["allowed_targets"]["repos"].append(
            "fullsend-ai/fullsend"
        )
        record = by_name(
            records({FLEET: manifest(base)}, {FLEET: manifest(head)})
        )["konflux-ci/a"]
        self.assertEqual(
            record["fields"], ["config.tracker.github.allowed_targets.repos"]
        )
        self.assertTrue(record["repaired_only"])
        self.assertTrue(record["install"])

    def test_another_repaired_block_is_flagged_as_repaired(self):
        record = by_name(
            records(
                {FLEET: manifest(entry("konflux-ci/a"))},
                {FLEET: manifest(entry("konflux-ci/a", project="elsewhere"))},
            )
        )["konflux-ci/a"]
        self.assertEqual(record["fields"], ["config.inference.project"])
        self.assertTrue(record["repaired_only"])

    def test_a_declared_field_change_is_not_flagged_as_repaired(self):
        record = by_name(
            records(
                {FLEET: manifest(entry("konflux-ci/a"))},
                {FLEET: manifest(entry("konflux-ci/a", roles=("fullsend",)))},
            )
        )["konflux-ci/a"]
        self.assertEqual(record["fields"], ["config.roles"])
        self.assertFalse(record["repaired_only"])

    def test_a_change_of_both_kinds_lists_every_field(self):
        base = entry("konflux-ci/a")
        head = entry("konflux-ci/a", roles=("fullsend",))
        head["config"]["tracker"]["github"]["allowed_targets"]["repos"].append(
            "fullsend-ai/fullsend"
        )
        record = by_name(
            records({FLEET: manifest(base)}, {FLEET: manifest(head)})
        )["konflux-ci/a"]
        self.assertEqual(
            record["fields"],
            ["config.roles", "config.tracker.github.allowed_targets.repos"],
        )
        self.assertFalse(record["repaired_only"])

    def test_a_non_string_key_does_not_crash_the_plan(self):
        base = entry("konflux-ci/a")
        head = entry("konflux-ci/a")
        head[7] = "numeric"
        record = by_name(
            records({FLEET: manifest(base)}, {FLEET: manifest(head)})
        )["konflux-ci/a"]
        self.assertEqual(record["fields"], ["7"])

    def test_a_manifest_level_change_is_not_a_repository_change(self):
        self.assertEqual(
            records(
                {
                    FLEET: manifest(
                        entry("konflux-ci/a"), fullsend_ref="v0.56.1"
                    )
                },
                {
                    FLEET: manifest(
                        entry("konflux-ci/a"), fullsend_ref="v0.57.1"
                    )
                },
            ),
            [],
        )


class SummaryTests(unittest.TestCase):
    def test_the_summary_counts_each_change_and_the_installs(self):
        self.assertEqual(
            plan(
                {
                    FLEET: manifest(
                        entry("konflux-ci/a", project="before"),
                        entry("konflux-ci/b"),
                    ),
                    TEAM: manifest(entry("konflux-ci/c")),
                },
                {
                    FLEET: manifest(
                        entry("konflux-ci/a", project="after"),
                        entry("konflux-ci/d"),
                    ),
                    TEAM: manifest(entry("konflux-ci/b")),
                },
            )["summary"],
            "4 repositories: 1 added, 1 updated, 1 moved, 1 removed; "
            "2 to install",
        )

    def test_one_repository_is_not_a_plural(self):
        self.assertEqual(
            plan(
                {TEAM: manifest()}, {FLEET: manifest(entry("konflux-ci/a"))}
            )["summary"],
            "1 repository: 1 added; 1 to install",
        )


class CannotPlanTests(unittest.TestCase):
    def test_a_duplicate_declaration_cannot_be_planned(self):
        with self.assertRaises(pa.CannotPlan) as raised:
            plan(
                {FLEET: manifest(entry("konflux-ci/a"))},
                {
                    FLEET: manifest(entry("konflux-ci/a")),
                    TEAM: manifest(entry("konflux-ci/a")),
                },
            )
        self.assertIn("declared twice", str(raised.exception))

    def test_an_entry_without_a_name_cannot_be_planned(self):
        text = manifest(entry("konflux-ci/a")).replace(
            "name: konflux-ci/a", "ref: konflux-ci/a"
        )
        with self.assertRaises(pa.CannotPlan):
            plan({FLEET: manifest()}, {FLEET: text})

    def test_a_manifest_that_is_not_a_mapping_cannot_be_planned(self):
        with self.assertRaises(pa.CannotPlan):
            plan({FLEET: manifest()}, {FLEET: "- just a list\n"})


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
        self.assertEqual(
            json.loads(out.stdout),
            {
                "repositories": [
                    {
                        "name": "konflux-ci/b",
                        "change": "added",
                        "manifest": TEAM,
                        "manifest_before": None,
                        "install": True,
                    }
                ],
                "summary": "1 repository: 1 added; 1 to install",
            },
        )

    def test_the_cli_exits_two_and_prints_nothing_for_a_duplicate(self):
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {
                FLEET: manifest(entry("konflux-ci/a")),
                TEAM: manifest(entry("konflux-ci/a")),
            },
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("error:", out.stderr)
        self.assertIn("declared twice", out.stderr)

    def test_the_cli_exits_two_for_a_manifest_that_does_not_parse(self):
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {FLEET: "github: [\n"},
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("does not parse as YAML", out.stderr)

    def test_the_cli_exits_two_for_a_revision_with_no_manifest(self):
        out = self.run_cli({FLEET: manifest(entry("konflux-ci/a"))}, {})
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("holds no repos.yaml", out.stderr)

    def test_the_cli_exits_two_for_a_manifest_that_is_not_utf8(self):
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/a"))},
            {FLEET: b"github:\n  repos: [\xff]\n"},
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("cannot read", out.stderr)

    def test_the_cli_exits_two_for_a_repeated_mapping_key(self):
        # Parsed naively, this head declares only konflux-ci/other: the plan
        # would report a removal the manifest never made.
        head = (
            "version: 1\n"
            "github:\n"
            "    repos: [{name: konflux-ci/kept}]\n"
            "github:\n"
            "    repos: [{name: konflux-ci/other}]\n"
        )
        out = self.run_cli(
            {FLEET: manifest(entry("konflux-ci/kept"))}, {FLEET: head}
        )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("duplicate", out.stderr)

    def test_the_cli_exits_two_for_an_unreadable_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "base")
            head = os.path.join(tmp, "head")
            write_tree(base, {FLEET: manifest(entry("konflux-ci/a"))})
            write_tree(head, {FLEET: manifest(entry("konflux-ci/a"))})
            team = {
                "konflux-ci/team/repos.yaml": manifest(entry("konflux-ci/b"))
            }
            write_tree(head, team)
            hidden = os.path.join(head, "konflux-ci", "team")
            os.chmod(hidden, 0o000)
            try:
                try:
                    os.listdir(hidden)
                except PermissionError:
                    pass
                else:
                    self.skipTest("this user can read a mode-000 directory")
                out = subprocess.run(
                    [sys.executable, "-B", SCRIPT, base, head],
                    capture_output=True,
                    text=True,
                )
            finally:
                os.chmod(hidden, 0o755)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("cannot read", out.stderr)

    def test_the_cli_exits_two_for_a_revision_that_is_not_there(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "base")
            write_tree(base, {FLEET: manifest(entry("konflux-ci/a"))})
            out = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    SCRIPT,
                    base,
                    os.path.join(tmp, "absent"),
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, "")
        self.assertIn("not a directory", out.stderr)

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
