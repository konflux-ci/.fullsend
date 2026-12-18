"""Tests for the non-managed fullsend pin rewriter.

Two seams: the pure `rewrite` function (file contents and the three release
inputs in, new contents, changes and problems out) and the CLI (writes the
files, prints a unified diff, exits 0 / 1 / 2). No network, no token.
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import rewrite_pins as rp  # noqa: E402

TAG = "v0.58.0"
COMMIT = "c34159a7bda2872758778b456b6fb9b9e211bd62"
OLD_TAG = "v0.57.1"
OLD_COMMIT = "d11de3ea0dde5aa652110b6716c19e000c426df7"
IMAGE = (
    "ghcr.io/fullsend-ai/fullsend-sandbox@sha256:"
    "bbad1fb38a2345a232bf49b6edb24ac63c4210780ea63ea89f820ba328e0dea4"
)
OLD_IMAGE = (
    "ghcr.io/fullsend-ai/fullsend-sandbox@sha256:"
    "0cf64e79147c6c75f56ae7593f96d416e8c8f1b8bbe2aaa58a056ffb78dcf41b"
)
OLD_AGENTS = "ea29de9bb8b1729b04c0597b48a5c7aae62deb71"
SANDBOX = "ghcr.io/fullsend-ai/fullsend-sandbox"
OLD_DIGEST = "c31ab2ff59b288ad1b8e3755751549c00c1606649cdb239bbbe5df58ba6f3112"
WORKFLOW = ".github/workflows/bump.yml"
HARNESS = ".fullsend/harness/review.yaml"


def run(files, managed=()):
    return rp.rewrite(
        files, tag=TAG, commit=COMMIT, sandbox_image=IMAGE, managed=managed
    )


def workflow_text(ref=OLD_COMMIT, comment=f"# {OLD_TAG}"):
    return (
        "jobs:\n"
        "  dispatch:\n"
        "    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@"
        f"{ref}  {comment}\n"
    )


def action_text(ref=OLD_COMMIT, comment=f"# {OLD_TAG}", version=OLD_TAG):
    return (
        "jobs:\n"
        "  bump:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        f"      - uses: fullsend-ai/fullsend@{ref}  {comment}\n"
        "        with:\n"
        f"          version: {version}\n"
        "          dry_run: true\n"
        "      - uses: actions/upload-artifact@v4\n"
    )


def base_text(ref=OLD_AGENTS, digest=OLD_DIGEST, comment=None):
    line = (
        "base: https://raw.githubusercontent.com/fullsend-ai/agents/"
        f"{ref}/harness/review.yaml#sha256={digest}"
    )
    if comment:
        line += f"  # {comment}"
    return "# Review overlay.\n" + line + "\nenv:\n  runner:\n    X: y\n"


def image_text(image=OLD_IMAGE):
    return "# No base.\nimage: " + image + "\nagent: agents/x.md\n"


class WorkflowTests(unittest.TestCase):
    def test_uses_ref_and_tag_comment_move_together(self):
        result = run({WORKFLOW: workflow_text()})
        self.assertEqual(result.problems, [])
        self.assertEqual(
            result.contents[WORKFLOW],
            workflow_text(COMMIT, f"# {TAG}"),
        )
        self.assertEqual([c.kind for c in result.changes], ["uses"])

    def test_a_stale_tag_comment_moves_when_the_ref_is_already_right(self):
        text = workflow_text(ref=COMMIT, comment=f"# {OLD_TAG}")
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(
            result.contents[WORKFLOW],
            workflow_text(ref=COMMIT, comment=f"# {TAG}"),
        )
        self.assertEqual([c.kind for c in result.changes], ["uses"])
        self.assertEqual(run(result.contents).changes, [])

    def test_second_run_over_its_own_output_changes_nothing(self):
        first = run({WORKFLOW: workflow_text()})
        second = run(first.contents)
        self.assertEqual(second.changes, [])
        self.assertEqual(second.problems, [])
        self.assertEqual(second.contents[WORKFLOW], first.contents[WORKFLOW])

    def test_action_step_version_moves_with_its_ref(self):
        result = run({WORKFLOW: action_text()})
        self.assertEqual(result.problems, [])
        self.assertEqual(
            result.contents[WORKFLOW], action_text(COMMIT, f"# {TAG}", TAG)
        )
        self.assertEqual(
            [(c.kind, c.line) for c in result.changes],
            [("uses", 5), ("version", 7)],
        )
        self.assertEqual(run(result.contents).changes, [])

    def test_a_comments_only_workflow_is_skipped(self):
        text = (
            "# This workflow is disabled.\n"
            "#\n"
            "# name: auto-merge\n"
            "# on: pull_request\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[WORKFLOW], text)

    def test_a_comments_only_workflow_does_not_stop_other_pins(self):
        disabled = ".github/workflows/disabled.yaml"
        text = "# This workflow is disabled.\n# on: pull_request\n"
        result = run({disabled: text, WORKFLOW: workflow_text()})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[disabled], text)
        self.assertEqual(
            result.contents[WORKFLOW], workflow_text(COMMIT, f"# {TAG}")
        )
        self.assertEqual([c.path for c in result.changes], [WORKFLOW])

    def test_a_top_level_list_is_still_refused(self):
        text = "- one\n- two\n"
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[WORKFLOW], text)
        self.assertEqual(len(result.problems), 1)
        self.assertIn("is not a YAML mapping", result.problems[0])

    def test_repository_with_no_pins_is_a_no_change(self):
        text = "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n"
        result = run({WORKFLOW: text, HARNESS: "agent: agents/x.md\n"})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[WORKFLOW], text)

    def test_short_sha_is_reported_not_rewritten(self):
        result = run({WORKFLOW: workflow_text(ref="d11de3e")})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[WORKFLOW], workflow_text(ref="d11de3e"))
        self.assertEqual(len(result.problems), 1)
        self.assertIn("abbreviated SHA", result.problems[0])
        self.assertIn(WORKFLOW, result.problems[0])

    def test_tag_comment_disagreeing_with_the_ref_is_reported(self):
        text = workflow_text(ref=OLD_TAG, comment="# v0.56.1")
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[WORKFLOW], text)
        self.assertEqual(len(result.problems), 1)
        self.assertIn("disagrees", result.problems[0])

    def test_missing_tag_comment_is_reported(self):
        text = (
            "jobs:\n"
            "  dispatch:\n"
            "    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@"
            f"{OLD_COMMIT}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.problems), 1)
        self.assertIn("no rendered '# v0.58.0' comment", result.problems[0])

    def test_space_before_the_colon_still_moves_the_pin(self):
        text = (
            "jobs:\n"
            "  dispatch:\n"
            "    uses : fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@"
            f"{OLD_COMMIT}  # {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertIn(COMMIT, result.contents[WORKFLOW])

    def test_a_different_action_starting_with_fullsend_ai_fullsend_is_left_alone(self):
        text = "jobs:\n  x:\n    steps:\n      - uses: fullsend-ai/fullsend-action@v1\n"
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[WORKFLOW], text)

    def test_a_folded_non_fullsend_uses_is_left_alone(self):
        text = (
            "jobs:\n  x:\n    steps:\n"
            "      - uses: >-\n          actions/checkout@v4\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])

    def test_folded_uses_is_refused_and_named(self):
        text = (
            "jobs:\n"
            "  x:\n"
            "    uses: >-\n"
            "      fullsend-ai/fullsend/.github/workflows/x.yml@"
            f"{OLD_COMMIT}  # {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.problems), 1)
        self.assertIn(WORKFLOW, result.problems[0])

    def test_version_before_uses_in_the_same_step_moves_too(self):
        text = (
            "jobs:\n"
            "  bump:\n"
            "    steps:\n"
            "      - with:\n"
            f"          version: {OLD_TAG}\n"
            f"        uses: fullsend-ai/fullsend@{OLD_COMMIT}  # {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(
            [(c.kind, c.line) for c in result.changes],
            [("uses", 6), ("version", 5)],
        )
        self.assertIn(f"version: {TAG}", result.contents[WORKFLOW])

    def test_quoted_version_is_rewritten(self):
        result = run({WORKFLOW: action_text(version='"' + OLD_TAG + '"')})
        self.assertEqual(result.problems, [])
        self.assertIn(f'version: "{TAG}"', result.contents[WORKFLOW])

    def test_workflow_not_provable_as_a_caller_is_refused_and_named(self):
        text = (
            "jobs:\n  x:\n    uses: "
            "fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.problems), 1)
        self.assertIn(WORKFLOW, result.problems[0])
        self.assertIn("not a pinned", result.problems[0])

    def test_mutable_ref_is_refused(self):
        text = workflow_text(ref="main", comment="# main")
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertIn("mutable ref", result.problems[0])


class HarnessTests(unittest.TestCase):
    def test_a_comments_only_harness_is_skipped(self):
        text = (
            "# This harness is disabled.\n"
            "#\n"
            "# image: " + OLD_IMAGE + "\n"
            "# agent: agents/x.md\n"
        )
        result = run({HARNESS: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[HARNESS], text)

    def test_a_base_pin_is_reported_and_left_byte_identical(self):
        text = base_text()
        result = run({HARNESS: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[HARNESS], text)
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.reports), 1)
        self.assertIn(f"{HARNESS}:2: base pin", result.reports[0])

    def test_a_fullsend_scoped_base_is_reported_too(self):
        text = (
            "base: https://raw.githubusercontent.com/fullsend-ai/fullsend/"
            f"{OLD_COMMIT}/internal/scaffold/fullsend-repo/policies/base.yaml"
            f"#sha256={OLD_DIGEST}\n"
        )
        result = run({HARNESS: text})
        self.assertEqual(result.contents[HARNESS], text)
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.reports), 1)

    def test_a_base_is_reported_on_every_run(self):
        first = run({HARNESS: base_text(comment=OLD_TAG)})
        second = run(first.contents)
        self.assertEqual(second.changes, [])
        self.assertEqual(second.problems, [])
        self.assertEqual(second.reports, first.reports)

    def test_image_of_a_harness_with_no_base_takes_the_sandbox_image(self):
        result = run({HARNESS: image_text()})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[HARNESS], image_text(IMAGE))
        self.assertEqual([c.kind for c in result.changes], ["image"])
        self.assertEqual(run(result.contents).changes, [])

    def test_image_is_left_alone_when_the_harness_has_a_base(self):
        text = base_text() + f"image: {OLD_IMAGE}\n"
        result = run({HARNESS: text})
        self.assertNotIn(IMAGE, result.contents[HARNESS])
        self.assertEqual(len(result.reports), 1)

    def test_a_local_base_is_reported_like_any_other(self):
        text = "base: harness/shared.yaml\n"
        result = run({HARNESS: text})
        self.assertEqual(result.contents[HARNESS], text)
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(len(result.reports), 1)

    def test_a_base_without_an_integrity_digest_is_still_only_reported(self):
        text = (
            "base: https://raw.githubusercontent.com/fullsend-ai/agents/"
            f"{OLD_AGENTS}/harness/review.yaml\n"
        )
        result = run({HARNESS: text})
        self.assertEqual(result.contents[HARNESS], text)
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(len(result.reports), 1)


class CustomizedOverlayTests(unittest.TestCase):
    CUSTOM = ".fullsend/customized/harness/review.yaml"

    def test_a_customized_base_pin_is_reported_and_left_alone(self):
        text = base_text()
        result = run({self.CUSTOM: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[self.CUSTOM], text)
        self.assertEqual(result.changes, [])
        self.assertIn(f"{self.CUSTOM}:2: base pin", result.reports[0])

    def test_a_customized_harness_with_no_base_takes_the_sandbox_image(self):
        result = run({self.CUSTOM: image_text()})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[self.CUSTOM], image_text(IMAGE))
        self.assertEqual([c.kind for c in result.changes], ["image"])


class ManagedTests(unittest.TestCase):
    def test_a_managed_path_is_never_rewritten(self):
        managed = {".github/workflows/fullsend.yaml"}
        text = workflow_text()
        result = run({".github/workflows/fullsend.yaml": text}, managed=managed)
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[".github/workflows/fullsend.yaml"], text)

    def test_a_managed_poller_path_is_never_rewritten_even_when_unmarked(self):
        poller = ".github/workflows/fullsend-poll-jira.yml"
        text = "# a user copy, no marker\n" + workflow_text()
        result = run({poller: text}, managed={poller})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[poller], text)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, path, text):
        target = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, path):
        with open(os.path.join(self.root, path), encoding="utf-8") as fh:
            return fh.read()

    def toolchain(self, managed=(), revision=COMMIT, name="toolchain"):
        """A facts binary with the revision record the real toolchain writes."""
        directory = os.path.join(self.root, name)
        os.makedirs(directory, exist_ok=True)
        facts = os.path.join(directory, "release-facts")
        with open(facts, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n" + "".join(f"echo '{path}'\n" for path in managed))
        os.chmod(facts, 0o755)
        with open(
            os.path.join(directory, "fullsend-source-revision"), "w", encoding="utf-8"
        ) as handle:
            handle.write(revision + "\n")
        return facts

    def invoke(self, managed=(), tag=TAG, commit=COMMIT, image=IMAGE, facts=None):
        facts = facts or self.toolchain(managed)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = rp.main(
                [
                    self.root,
                    "--tag", tag,
                    "--commit", commit,
                    "--sandbox-image", image,
                    "--release-facts", facts,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def test_changed_checkout_writes_the_pins_and_prints_one_diff(self):
        self.write(WORKFLOW, workflow_text())
        self.write(HARNESS, image_text())
        code, out, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("--- a/" + WORKFLOW, out)
        self.assertIn("+++ b/" + WORKFLOW, out)
        self.assertIn(COMMIT, self.read(WORKFLOW))
        self.assertEqual(self.read(HARNESS), image_text(IMAGE))

    def test_only_base_pins_exit_zero_with_the_report_on_stdout(self):
        self.write(HARNESS, base_text())
        code, out, err = self.invoke()
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"{HARNESS}:2: base pin", out)
        self.assertNotIn("--- a/", out)
        self.assertEqual(self.read(HARNESS), base_text())

    def test_a_comment_only_move_is_written_and_exits_one(self):
        self.write(WORKFLOW, workflow_text(ref=COMMIT, comment=f"# {OLD_TAG}"))
        code, out, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn(f"# {TAG}", self.read(WORKFLOW))
        self.assertIn("--- a/" + WORKFLOW, out)

    def test_running_twice_prints_one_diff_then_none(self):
        self.write(WORKFLOW, workflow_text())
        first, first_out, _ = self.invoke()
        second, second_out, _ = self.invoke()
        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertNotEqual(first_out, "")
        self.assertEqual(second_out, "")

    def test_malformed_pin_exits_two_and_writes_nothing(self):
        self.write(WORKFLOW, workflow_text(ref="d11de3e"))
        code, out, err = self.invoke()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("abbreviated SHA", err)
        self.assertEqual(self.read(WORKFLOW), workflow_text(ref="d11de3e"))

    def test_managed_file_never_appears_in_the_diff(self):
        self.write(".github/workflows/fullsend.yaml", workflow_text())
        self.write(WORKFLOW, workflow_text())
        code, out, _ = self.invoke(managed={".github/workflows/fullsend.yaml"})
        self.assertEqual(code, 1)
        self.assertNotIn(".github/workflows/fullsend.yaml", out)
        self.assertIn("--- a/" + WORKFLOW, out)

    def test_nothing_to_do_exits_zero(self):
        self.write(WORKFLOW, "jobs: {}\n")
        code, out, err = self.invoke()
        self.assertEqual((code, out, err), (0, "", ""))

    def test_harnesses_under_the_customized_overlay_are_discovered(self):
        path = ".fullsend/customized/harness/review.yaml"
        self.write(path, image_text())
        code, _, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(self.read(path), image_text(IMAGE))

    def test_a_missing_release_facts_binary_exits_two(self):
        self.write(WORKFLOW, workflow_text())
        facts = self.toolchain()
        os.unlink(facts)
        code, out, err = self.invoke(facts=facts)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("cannot list the release's managed paths", err)

    def test_release_facts_from_another_commit_is_refused(self):
        self.write(WORKFLOW, workflow_text())
        code, out, err = self.invoke(
            facts=self.toolchain(revision="e" * 40, name="other")
        )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("were built from", err)
        self.assertIn("e" * 40, err)
        self.assertEqual(self.read(WORKFLOW), workflow_text())

    def test_a_branch_name_is_not_a_release_tag(self):
        self.write(WORKFLOW, workflow_text())
        code, out, err = self.invoke(tag="main")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("release tag", err)

    def test_a_tag_only_sandbox_image_is_refused(self):
        self.write(HARNESS, image_text())
        code, out, err = self.invoke(image=SANDBOX + ":latest")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("sha256", err)
        self.assertEqual(self.read(HARNESS), image_text())

    def test_a_symlink_is_refused_and_its_target_untouched(self):
        outside = os.path.join(self.root, "outside.yml")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write(workflow_text())
        os.makedirs(os.path.join(self.root, ".github", "workflows"))
        os.symlink(outside, os.path.join(self.root, WORKFLOW))
        code, out, err = self.invoke()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("symbolic link", err)
        self.assertEqual(self.read("outside.yml"), workflow_text())

    def test_an_unreadable_workflow_directory_exits_two(self):
        self.write(WORKFLOW, workflow_text())
        directory = os.path.join(self.root, ".github", "workflows")
        os.chmod(directory, 0o000)
        self.addCleanup(os.chmod, directory, 0o755)
        code, out, err = self.invoke()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("cannot inspect the checkout", err)

    def test_invalid_utf8_exits_two(self):
        path = os.path.join(self.root, WORKFLOW)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"jobs:\n\xff\n")
        code, out, err = self.invoke()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("utf-8", err)

    def test_crlf_is_preserved_outside_the_pin(self):
        self.write(WORKFLOW, workflow_text().replace("\n", "\r\n"))
        code, _, _ = self.invoke()
        self.assertEqual(code, 1)
        with open(os.path.join(self.root, WORKFLOW), "rb") as handle:
            data = handle.read()
        self.assertEqual(data.count(b"\r\n"), workflow_text().count("\n"))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_a_failed_write_leaves_every_file_unchanged(self):
        self.write(WORKFLOW, workflow_text())
        directory = os.path.join(self.root, ".github", "workflows")
        os.chmod(directory, 0o555)
        self.addCleanup(os.chmod, directory, 0o755)
        code, out, err = self.invoke()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("writing the checkout", err)
        self.assertEqual(self.read(WORKFLOW), workflow_text())


class QodoRegressionTests(unittest.TestCase):
    """Shapes the line-based first cut got wrong (PR #61 review)."""

    def test_quoted_uses_key_is_rewritten(self):
        text = (
            "jobs:\n  j:\n    \"uses\": "
            f"fullsend-ai/fullsend/.github/workflows/x.yml@{OLD_COMMIT}  # {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertIn(COMMIT, result.contents[WORKFLOW])

    def test_inline_with_version_is_rewritten(self):
        text = (
            "jobs:\n  j:\n    steps:\n"
            f"      - uses: fullsend-ai/fullsend@{OLD_COMMIT}  # {OLD_TAG}\n"
            f"        with: {{version: {OLD_TAG}}}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertIn(f"{{version: {TAG}}}", result.contents[WORKFLOW])

    def test_env_version_is_not_the_action_input(self):
        text = (
            "jobs:\n  j:\n    steps:\n"
            f"      - uses: fullsend-ai/fullsend@{OLD_COMMIT}  # {OLD_TAG}\n"
            "        env:\n"
            f"          version: {OLD_TAG}\n"
            "        with:\n"
            f"          version: {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertIn(
            f"env:\n          version: {OLD_TAG}\n", result.contents[WORKFLOW]
        )
        self.assertIn(
            f"with:\n          version: {TAG}\n", result.contents[WORKFLOW]
        )

    def test_a_standalone_dash_sibling_step_is_not_touched(self):
        text = (
            "jobs:\n  j:\n    steps:\n"
            f"      - uses: fullsend-ai/fullsend@{OLD_COMMIT}  # {OLD_TAG}\n"
            "        name: fullsend\n"
            "      -\n"
            "        uses: actions/checkout@v4\n"
            "        with:\n"
            "          version: v9.9.9\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.problems, [])
        self.assertIn("version: v9.9.9", result.contents[WORKFLOW])

    def test_a_uses_line_inside_a_run_block_is_not_a_pin(self):
        text = (
            "jobs:\n  j:\n    steps:\n"
            "      - name: doc\n"
            "        run: |\n"
            "          # example\n"
            f"          uses: fullsend-ai/fullsend/.github/workflows/x.yml@{OLD_COMMIT}"
            f"  # {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.problems, [])

    def test_a_quoted_base_key_is_reported_and_keeps_its_image(self):
        text = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'{OLD_AGENTS}/harness/h.yaml#sha256={OLD_DIGEST}"\n'
            f"image: {OLD_IMAGE}\n"
        )
        result = run({HARNESS: text})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.contents[HARNESS], text)
        self.assertIn(OLD_IMAGE, result.contents[HARNESS])
        self.assertEqual(len(result.reports), 1)

    def test_an_attached_hash_is_not_a_tag_comment(self):
        text = (
            "jobs:\n  j:\n    uses: fullsend-ai/fullsend/.github/workflows/"
            f"x.yml@{OLD_COMMIT}# {OLD_TAG}\n"
        )
        result = run({WORKFLOW: text})
        self.assertEqual(result.changes, [])
        self.assertEqual(result.contents[WORKFLOW], text)
        self.assertEqual(len(result.problems), 1)

    def test_a_prerelease_moves_then_converges(self):
        text = workflow_text()
        first = rp.rewrite(
            {WORKFLOW: text},
            tag="v0.59.0-rc.1",
            commit="c" * 40,
            sandbox_image=IMAGE,
        )
        self.assertEqual(first.problems, [])
        self.assertIn("# v0.59.0-rc.1", first.contents[WORKFLOW])
        second = rp.rewrite(
            first.contents,
            tag="v0.59.0-rc.1",
            commit="c" * 40,
            sandbox_image=IMAGE,
        )
        self.assertEqual(second.changes, [])
        self.assertEqual(second.problems, [])

    def test_a_mutable_sandbox_image_is_refused(self):
        result = rp.rewrite(
            {HARNESS: image_text()},
            tag=TAG,
            commit=COMMIT,
            sandbox_image=SANDBOX + ":latest",
        )
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.problems), 1)
        self.assertEqual(result.contents[HARNESS], image_text())

    def test_a_yaml_syntax_error_is_refused(self):
        result = run({WORKFLOW: "jobs: [\n"})
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.problems), 1)
        self.assertIn("does not parse as YAML", result.problems[0])

if __name__ == "__main__":
    unittest.main()
