"""Tests for the shared ownership definition.

The seams are `managed_paths(pin_or_checkout)` and `is_owned(path, text)`:
the paths the pinned release owns in a per-repo install, and whether an
existing file at one of them carries the release's ownership marker.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import fullsend_ownership as ownership  # noqa: E402

WORKFLOW_HEADER = (
    "# This file is managed by fullsend. Do not edit it directly.\n"
    "# Upstream: https://github.com/fullsend-ai/fullsend/blob/main/"
    "internal/scaffold/fullsend-repo/"
)


class CheckoutCase(unittest.TestCase):
    def checkout(self, templates=(), workflows=(), workflow_text=None):
        """A temporary fullsend checkout with the scaffold files named."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        scaffold = os.path.join(root, "internal", "scaffold", "fullsend-repo")
        for name in templates:
            path = os.path.join(scaffold, "templates", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("---\n")
        for name in workflows:
            path = os.path.join(scaffold, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(
                    workflow_text
                    if workflow_text is not None
                    else "---\n# fullsend-stage: prioritize\n"
                )
        return root

    def commit(self, root):
        env = dict(
            os.environ,
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.com",
        )
        subprocess.run(["git", "-C", root, "init", "-q"], check=True, env=env)
        subprocess.run(["git", "-C", root, "add", "."], check=True, env=env)
        subprocess.run(["git", "-C", root, "commit", "-qm", "pin"], check=True, env=env)


class ManagedPathsTests(CheckoutCase):
    def test_a_pre_fork_pin_owns_the_shim_poller_prioritize_and_config(self):
        root = self.checkout(
            templates=("shim-per-repo.yaml", "jira-poll-per-repo.yaml"),
            workflows=(".github/workflows/prioritize.yml",),
        )
        self.assertEqual(
            ownership.managed_paths(root),
            [
                ".fullsend/config.yaml",
                ".github/workflows/fullsend-poll-jira.yml",
                ".github/workflows/fullsend.yaml",
                ".github/workflows/prioritize.yml",
            ],
        )

    def test_the_fork_stub_appears_when_the_pin_ships_its_template(self):
        root = self.checkout(
            templates=(
                "shim-per-repo.yaml",
                "jira-poll-per-repo.yaml",
                "fork-pr-per-repo.yaml",
            ),
            workflows=(".github/workflows/prioritize.yml",),
        )
        self.assertIn(
            ".github/workflows/fullsend-fork-pr.yaml", ownership.managed_paths(root)
        )

    def test_a_template_with_no_known_destination_is_an_error(self):
        root = self.checkout(templates=("mystery-per-repo.yaml",))
        with self.assertRaisesRegex(ValueError, "mystery-per-repo.yaml"):
            ownership.managed_paths(root)

    def test_a_scaffold_workflow_without_a_stage_marker_is_not_managed(self):
        root = self.checkout(
            templates=("shim-per-repo.yaml",),
            workflows=(".github/workflows/lint.yml",),
            workflow_text="name: lint\n",
        )
        self.assertNotIn(".github/workflows/lint.yml", ownership.managed_paths(root))

    def test_every_marked_stage_caller_is_managed(self):
        root = self.checkout(
            templates=("shim-per-repo.yaml",),
            workflows=(
                ".github/workflows/prioritize.yml",
                ".github/workflows/extra.yml",
            ),
        )
        self.assertIn(".github/workflows/extra.yml", ownership.managed_paths(root))


class ManagedPathsFromRefTests(CheckoutCase):
    def test_a_git_ref_reads_the_same_tree_from_the_source_checkout(self):
        root = self.checkout(
            templates=("shim-per-repo.yaml", "jira-poll-per-repo.yaml"),
            workflows=(".github/workflows/prioritize.yml",),
        )
        self.commit(root)
        with unittest.mock.patch.dict(os.environ, {"FULLSEND_SRC": root}):
            self.assertEqual(
                ownership.managed_paths("HEAD"),
                ownership.managed_paths(root),
            )

    def test_a_ref_without_the_scaffold_tree_is_an_error(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "elsewhere"))
        with open(os.path.join(root, "elsewhere", "x"), "w", encoding="utf-8") as fh:
            fh.write("x")
        self.commit(root)
        with unittest.mock.patch.dict(os.environ, {"FULLSEND_SRC": root}):
            with self.assertRaisesRegex(ValueError, "has no .*fullsend-repo tree"):
                ownership.managed_paths("HEAD")

    def test_a_non_ascii_template_is_rejected_by_ref_and_checkout(self):
        root = self.checkout(templates=("café-per-repo.yaml",))
        self.commit(root)
        with unittest.mock.patch.dict(os.environ, {"FULLSEND_SRC": root}):
            with self.assertRaisesRegex(ValueError, "café-per-repo.yaml"):
                ownership.managed_paths("HEAD")
        with self.assertRaisesRegex(ValueError, "café-per-repo.yaml"):
            ownership.managed_paths(root)


class IsOwnedTests(unittest.TestCase):
    POLLER = ".github/workflows/fullsend-poll-jira.yml"
    CONFIG = ".fullsend/config.yaml"
    SHIM = ".github/workflows/fullsend.yaml"

    def test_an_unmarked_poller_is_user_owned(self):
        self.assertFalse(ownership.is_owned(self.POLLER, "name: my poller\n"))

    def test_the_component_marker_owns_the_poller(self):
        text = "---\n# fullsend-component: jira-poll\nname: poll\n"
        self.assertTrue(ownership.is_owned(self.POLLER, text))

    def test_the_component_marker_is_matched_after_leading_space(self):
        text = "---\n  # fullsend-component: jira-poll\n"
        self.assertTrue(ownership.is_owned(self.POLLER, text))

    def test_the_managed_workflow_header_does_not_own_the_poller_path(self):
        self.assertFalse(ownership.is_owned(self.POLLER, WORKFLOW_HEADER))

    def test_the_managed_config_header_owns_the_config(self):
        text = (
            "# This file is managed by 'fullsend repos': repos-config-v1\n"
            "# Do not edit this file directly; changes will be overwritten.\n"
            "version: '1'\n"
        )
        self.assertTrue(ownership.is_owned(self.CONFIG, text))

    def test_a_markerless_config_is_user_owned(self):
        self.assertFalse(ownership.is_owned(self.CONFIG, "version: '1'\n"))

    def test_the_two_line_managed_workflow_header_owns_a_workflow(self):
        text = WORKFLOW_HEADER + self.SHIM + "\nname: x\n"
        self.assertTrue(ownership.is_owned(self.SHIM, text))

    def test_the_workflow_header_without_its_upstream_line_is_user_owned(self):
        text = "# This file is managed by fullsend. Do not edit it directly.\n"
        self.assertFalse(ownership.is_owned(self.SHIM, text))

    def test_an_unknown_path_is_not_owned_even_with_the_header(self):
        self.assertFalse(ownership.is_owned("README.md", WORKFLOW_HEADER))


if __name__ == "__main__":
    unittest.main()
