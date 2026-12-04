"""Tests for the fleet-pin check: pin equality and rendered refs.

Both checks are pure text-in/verdict-out, so nothing here touches the network
or the fullsend CLI.
"""

import os
import subprocess
import sys
import tempfile
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import check_fleet_pin as cfp  # noqa: E402

PIN = "v0.57.1"
COMMIT = "d11de3ea0dde5aa652110b6716c19e000c426df7"


def manifest(ref):
    lines = ["version: 1", "github:", "    mint_url: https://mint.fullsend.sh"]
    if ref is not None:
        lines.append(f"    fullsend_ref: {ref}")
    lines.append("    repos: []")
    return "\n".join(lines) + "\n"


def workflow(ref=COMMIT, comment=PIN, spaces="  "):
    tail = "" if comment is None else f"{spaces}# {comment}"
    return (
        "jobs:\n"
        "  dispatch:\n"
        f"    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@{ref}{tail}\n"
    )


def quoted_workflow(ref=COMMIT, comment=PIN, quote='"'):
    tail = "" if comment is None else f"  # {comment}"
    return (
        "jobs:\n"
        "  dispatch:\n"
        f"    uses: {quote}fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@{ref}{quote}{tail}\n"
    )


class PinFileTests(unittest.TestCase):
    def test_single_line_pin(self):
        self.assertEqual(cfp.read_pin("v0.57.1\n"), PIN)

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(cfp.read_pin("  v0.57.1  \n\n"), PIN)

    def test_invalid_characters_rejected(self):
        with self.assertRaises(ValueError):
            cfp.read_pin("v0.57.1 # not a pin\n")

    def test_second_line_rejected(self):
        with self.assertRaises(ValueError):
            cfp.read_pin("v0.57.1\nv0.58.0\n")


class ManifestPinTests(unittest.TestCase):
    def test_manifest_matching_pin_passes(self):
        self.assertEqual(cfp.check_manifest_text(manifest(PIN), PIN), [])

    def test_manifest_that_differs_names_both_values(self):
        problems = cfp.check_manifest_text(manifest("v0.56.1"), PIN)
        self.assertEqual(len(problems), 1)
        self.assertIn("v0.56.1", problems[0])
        self.assertIn(PIN, problems[0])

    def test_missing_ref_fails(self):
        problems = cfp.check_manifest_text(manifest(None), PIN)
        self.assertEqual(len(problems), 1)
        self.assertIn("missing", problems[0])

    def test_only_the_github_section_is_checked(self):
        text = (
            "version: 1\n"
            f"github:\n    fullsend_ref: {PIN}\n"
            "gitlab:\n    fullsend_ref: v0.56.1\n"
        )
        self.assertEqual(cfp.check_manifest_text(text, PIN), [])


class RenderedRefTests(unittest.TestCase):
    def test_sha_and_comment_matching_the_pin_pass(self):
        self.assertEqual(cfp.check_workflow_text(workflow(), PIN, COMMIT), [])

    def test_one_space_before_the_comment_is_accepted(self):
        self.assertEqual(
            cfp.check_workflow_text(workflow(spaces=" "), PIN, COMMIT), []
        )

    def test_comment_tag_that_differs_names_both_values(self):
        problems = cfp.check_workflow_text(workflow(comment="v0.56.1"), PIN, COMMIT)
        self.assertEqual(len(problems), 1)
        self.assertIn("v0.56.1", problems[0])
        self.assertIn(PIN, problems[0])

    def test_hand_edited_ref_that_no_longer_matches_its_tag_fails(self):
        problems = cfp.check_workflow_text(workflow(ref="0" * 40), PIN, COMMIT)
        self.assertEqual(len(problems), 1)
        self.assertIn(COMMIT, problems[0])

    def test_missing_comment_fails(self):
        problems = cfp.check_workflow_text(workflow(comment=None), PIN, COMMIT)
        self.assertEqual(len(problems), 1)
        self.assertIn("comment", problems[0])

    def test_tag_ref_passes_before_the_commit_is_resolved(self):
        self.assertEqual(
            cfp.check_workflow_text(workflow(ref=PIN, comment=PIN), PIN, None), []
        )

    def test_mutable_tag_ref_fails_once_the_commit_is_resolved(self):
        problems = cfp.check_workflow_text(
            workflow(ref=PIN, comment=PIN), PIN, COMMIT
        )
        self.assertEqual(len(problems), 1)
        self.assertIn(PIN, problems[0])
        self.assertIn(COMMIT, problems[0])

    def test_sha_ref_without_a_resolved_commit_fails_closed(self):
        problems = cfp.check_workflow_text(workflow(), PIN, None)
        self.assertEqual(len(problems), 1)
        self.assertIn("cannot verify", problems[0])

    def test_other_reusable_workflows_are_ignored(self):
        text = "    uses: actions/checkout@v4\n    uses: other/actions/.github/workflows/x.yml@" + "ab" * 20 + "  # v1\n"
        self.assertEqual(cfp.check_workflow_text(text, PIN, COMMIT), [])

    def test_file_with_no_fullsend_refs_passes(self):
        self.assertEqual(cfp.check_workflow_text("jobs: {}\n", PIN, COMMIT), [])

    def test_a_directory_is_walked_for_workflow_files(self):
        with tempfile.TemporaryDirectory() as root:
            nested = os.path.join(root, "workflows")
            os.makedirs(nested)
            with open(os.path.join(nested, "bad.yml"), "w") as fh:
                fh.write(workflow(comment="v0.56.1"))
            with open(os.path.join(root, "ignored.txt"), "w") as fh:
                fh.write(workflow(comment="v0.56.1"))
            problems, files, refs = cfp.check_paths([root], PIN, COMMIT)
            self.assertEqual(files, 1)
            self.assertEqual(refs, 1)
            self.assertEqual(len(problems), 1)


class QuotedRefTests(unittest.TestCase):
    def test_double_quoted_ref_passes(self):
        self.assertEqual(
            cfp.check_workflow_text(quoted_workflow(), PIN, COMMIT), []
        )

    def test_single_quoted_ref_passes(self):
        self.assertEqual(
            cfp.check_workflow_text(quoted_workflow(quote="'"), PIN, COMMIT), []
        )

    def test_quoted_comment_mismatch_fails(self):
        problems = cfp.check_workflow_text(
            quoted_workflow(comment="v0.56.1"), PIN, COMMIT
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("v0.56.1", problems[0])

    def test_quoted_ref_mismatch_fails(self):
        problems = cfp.check_workflow_text(
            quoted_workflow(ref="0" * 40), PIN, COMMIT
        )
        self.assertEqual(len(problems), 1)
        self.assertIn(COMMIT, problems[0])

    def test_quoted_refs_are_counted(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "fullsend.yaml")
            with open(path, "w") as fh:
                fh.write(quoted_workflow())
                fh.write(quoted_workflow(quote="'"))
            problems, files, refs = cfp.check_paths([path], PIN, COMMIT)
            self.assertEqual((files, refs, problems), (1, 2, []))

    def test_file_with_every_ref_quoted_still_fails_a_bad_one(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "fullsend.yaml")
            with open(path, "w") as fh:
                fh.write(quoted_workflow())
                fh.write(quoted_workflow(ref="0" * 40, quote="'"))
            problems, files, refs = cfp.check_paths([path], PIN, COMMIT)
            self.assertEqual(files, 1)
            self.assertEqual(refs, 2)
            self.assertEqual(len(problems), 1)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, os.path.join(HACK, "check_fleet_pin.py"), *args],
            capture_output=True,
            text=True,
        )

    def test_manifest_cli_exit_status_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            pin_file = os.path.join(tmp, "fullsend.pin")
            bad = os.path.join(tmp, "repos.yaml")
            with open(pin_file, "w") as fh:
                fh.write(PIN + "\n")
            with open(bad, "w") as fh:
                fh.write(manifest("v0.56.1"))
            out = self.run_cli("manifest", pin_file, bad)
            self.assertEqual(out.returncode, 1)
            self.assertIn("v0.56.1", out.stdout)
            self.assertIn(PIN, out.stdout)

    def test_pin_cli_prints_the_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            pin_file = os.path.join(tmp, "fullsend.pin")
            with open(pin_file, "w") as fh:
                fh.write(PIN + "\n")
            out = self.run_cli("pin", pin_file)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), PIN)

    def test_pin_cli_rejects_a_malformed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            pin_file = os.path.join(tmp, "fullsend.pin")
            with open(pin_file, "w") as fh:
                fh.write("v0.57.1\nv0.58.0\n")
            out = self.run_cli("pin", pin_file)
            self.assertEqual(out.returncode, 2)

    def test_refs_cli_fails_a_quoted_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "fullsend.yaml")
            with open(bad, "w") as fh:
                fh.write(quoted_workflow(comment="v0.56.1"))
            out = self.run_cli("refs", "--tag", PIN, "--commit", COMMIT, bad)
            self.assertEqual(out.returncode, 1)
            self.assertIn("v0.56.1", out.stdout)

    def test_refs_cli_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "fullsend.yaml")
            with open(good, "w") as fh:
                fh.write(workflow())
            out = self.run_cli("refs", "--tag", PIN, "--commit", COMMIT, good)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
