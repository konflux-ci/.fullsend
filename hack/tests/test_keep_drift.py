"""Tests for the kept-drift fix-up's apply seam.

The seam is `apply_policy(rendered, entry)`: rendered managed files in, the
files after the declared values are applied plus the list of files that
changed. Expected bytes come from KFLUXDP-1479's rules, never from running the
rewriter again: runner slots the release fills from its compiled default take
`runs_on`; the shim's `on:` keeps only declared events with the release's
`types:`; a literal runner in a template is not a slot.
"""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import fleet  # noqa: E402
import keep_drift  # noqa: E402

SHIM = ".github/workflows/fullsend.yaml"
POLLER = ".github/workflows/fullsend-poll-jira.yml"
FORK = ".github/workflows/fullsend-fork-pr.yaml"
PRIORITIZE = ".github/workflows/prioritize.yml"

SHIM_TEXT = """\
name: fullsend

on:
  issues:
    types: [opened, edited, labeled]
  issue_comment:
    types: [created]
  pull_request:
    types: [opened, synchronize, ready_for_review, closed, labeled, unlabeled]
  pull_request_review:
    types: [submitted]

jobs:
  dispatch:
    if: >-
      github.event_name != 'pull_request'
      && (github.event_name != 'issue_comment'
       || startsWith(github.event.comment.body, '/fs-'))
    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@abc
    with:
      runner_image: ubuntu-24.04

  stop-fix:
    runs-on: ubuntu-24.04
    steps:
      - name: Label
        run: echo stop
"""

POLLER_TEXT = """\
name: fullsend Jira poll

on:
  schedule:
    - cron: "*/5 * * * *"

jobs:
  poll:
    uses: fullsend-ai/fullsend/.github/workflows/reusable-poll-jira.yml@abc
    with:
      runner_image: ubuntu-24.04

  dispatch:
    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@abc
    with:
      runner_image: ubuntu-24.04
"""

FORK_TEXT = """\
name: fullsend fork PR

on:
  pull_request:
    types: [opened]

jobs:
  fork:
    runs-on: ubuntu-latest
    steps:
      - run: echo fork
"""

PRIORITIZE_TEXT = """\
name: Prioritize

on:
  workflow_dispatch:

jobs:
  prioritize:
    uses: fullsend-ai/fullsend/.github/workflows/reusable-prioritize.yml@abc
    with:
      runner_image: ubuntu-24.04
"""


def rendered():
    return {
        SHIM: SHIM_TEXT,
        POLLER: POLLER_TEXT,
        FORK: FORK_TEXT,
        PRIORITIZE: PRIORITIZE_TEXT,
    }


class ApplyPolicyTests(unittest.TestCase):
    def test_a_runs_on_entry_sets_only_the_shim_runs_on(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runs_on="ubuntu-26.04"
        )
        files, changed = keep_drift.apply_policy(rendered(), entry)
        self.assertIn("runs-on: ubuntu-26.04", files[SHIM])
        self.assertIn("runner_image: ubuntu-24.04", files[SHIM])
        self.assertEqual(files[POLLER], POLLER_TEXT)
        self.assertEqual(files[PRIORITIZE], PRIORITIZE_TEXT)
        self.assertEqual(changed, [SHIM])

    def test_a_runner_image_entry_sets_only_the_named_file(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runner_image="ubuntu-26.04"
        )
        files, changed = keep_drift.apply_policy(rendered(), entry)
        self.assertIn("runner_image: ubuntu-26.04", files[SHIM])
        self.assertIn("runs-on: ubuntu-24.04", files[SHIM])
        self.assertEqual(files[POLLER], POLLER_TEXT)
        self.assertEqual(files[PRIORITIZE], PRIORITIZE_TEXT)
        self.assertEqual(changed, [SHIM])

    def test_runner_image_entries_are_applied_per_file(self):
        shim = keep_drift.PolicyEntry(
            "konflux-ci/konflux-clamav",
            SHIM,
            runs_on="ubuntu-26.04",
            runner_image="ubuntu-26.04",
        )
        prioritize = keep_drift.PolicyEntry(
            "konflux-ci/konflux-clamav",
            PRIORITIZE,
            runner_image="ubuntu-24.04",
        )
        files, changed = keep_drift.apply_policy(rendered(), [shim, prioritize])
        self.assertIn("runner_image: ubuntu-26.04", files[SHIM])
        self.assertIn("runs-on: ubuntu-26.04", files[SHIM])
        self.assertIn("runner_image: ubuntu-24.04", files[PRIORITIZE])
        self.assertEqual(files[POLLER], POLLER_TEXT)
        self.assertEqual(changed, [SHIM])

    def test_a_prioritize_image_entry_can_hold_a_different_value(self):
        shim = keep_drift.PolicyEntry(
            "konflux-ci/konflux-ci",
            SHIM,
            runs_on="ubuntu-26.04",
            runner_image="ubuntu-26.04",
        )
        prioritize = keep_drift.PolicyEntry(
            "konflux-ci/konflux-ci", PRIORITIZE, runner_image="ubuntu-26.04"
        )
        files, changed = keep_drift.apply_policy(rendered(), [shim, prioritize])
        self.assertIn("runner_image: ubuntu-26.04", files[SHIM])
        self.assertIn("runner_image: ubuntu-26.04", files[PRIORITIZE])
        self.assertEqual(changed, [SHIM, PRIORITIZE])

    def test_a_named_file_missing_from_the_render_is_an_error(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", POLLER, runner_image="ubuntu-26.04"
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: SHIM_TEXT}, entry)

    def test_events_on_a_file_other_than_the_shim_is_an_error(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", PRIORITIZE, events=("issue_comment",)
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy(rendered(), entry)

    def test_a_runs_on_expression_is_an_error(self):
        text = SHIM_TEXT.replace(
            "    runs-on: ubuntu-24.04", "    runs-on: ${{ matrix.os }}"
        )
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runs_on="ubuntu-26.04"
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: text}, entry)

    def test_a_runner_image_expression_is_an_error(self):
        text = SHIM_TEXT.replace(
            "    runner_image: ubuntu-24.04",
            "    runner_image: ${{ matrix.os }}",
        )
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runner_image="ubuntu-26.04"
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: text, POLLER: POLLER_TEXT}, entry)

    def test_the_fork_stubs_literal_runner_is_not_a_slot(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runs_on="ubuntu-26.04"
        )
        files, _ = keep_drift.apply_policy(rendered(), entry)
        self.assertIn("runs-on: ubuntu-latest", files[FORK])

    def test_events_keep_only_the_declared_event_and_its_types(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/image-controller", SHIM, events=("issue_comment",)
        )
        files, changed = keep_drift.apply_policy(rendered(), entry)
        on_block = files[SHIM][
            files[SHIM].index("on:") : files[SHIM].index("jobs:")
        ]
        self.assertEqual(
            on_block,
            """\
on:
  issue_comment:
    types: [created]

""",
        )
        self.assertIn("startsWith(github.event.comment.body, '/fs-')", files[SHIM])
        self.assertEqual(changed, [SHIM])

    def test_the_release_events_a_policy_excludes_are_named(self):
        self.assertEqual(
            keep_drift.undeclared_events(SHIM_TEXT, ("issue_comment",)),
            ("issues", "pull_request", "pull_request_review"),
        )

    def test_a_column_zero_comment_does_not_end_the_on_block(self):
        text = SHIM_TEXT.replace(
            "  pull_request:\n", "# a release comment\n  pull_request:\n"
        )
        entry = keep_drift.PolicyEntry(
            "konflux-ci/image-controller", SHIM, events=("issue_comment",)
        )
        files, _ = keep_drift.apply_policy({SHIM: text}, entry)
        self.assertNotIn("pull_request:", files[SHIM])
        self.assertNotIn("pull_request_review:", files[SHIM])

    def test_events_keep_the_managed_preamble(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/image-controller", SHIM, events=("issue_comment",)
        )
        files, _ = keep_drift.apply_policy(rendered(), entry)
        self.assertTrue(files[SHIM].startswith("name: fullsend\n\n"))

    def test_a_repository_with_no_policy_entry_is_untouched(self):
        files, changed = keep_drift.apply_policy(rendered(), None)
        self.assertEqual(files, rendered())
        self.assertEqual(changed, [])

    def test_a_declared_event_the_release_does_not_map_is_an_error(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, events=("workflow_run",)
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy(rendered(), entry)

    def test_a_declared_runner_with_no_slot_is_an_error(self):
        text = """\
name: no runners
jobs:
  dispatch:
    uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@abc
"""
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", SHIM, runs_on="ubuntu-26.04"
        )
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: text}, entry)


MANIFEST = """\
version: 1
github:
    fullsend_ref: v0.57.1
    repos:
        - name: konflux-ci/build-service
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


class KeepDriftTests(unittest.TestCase):
    def manifest(self, root, policy=POLICY, expected=EXPECTED):
        path = os.path.join(root, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(MANIFEST)
        if policy is not None:
            with open(
                os.path.join(root, "shim-policy.yaml"), "w", encoding="utf-8"
            ) as handle:
                handle.write(policy)
        if expected is not None:
            with open(
                os.path.join(root, "expected-drift.yaml"), "w", encoding="utf-8"
            ) as handle:
                handle.write(expected)
        return path

    def checkout(self, root, files, origin=None):
        path = os.path.join(root, "checkout")
        os.makedirs(path)
        subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
        self.write(path, files)
        subprocess.run(["git", "-C", path, "add", "-A"], check=True)
        subprocess.run(
            [
                "git", "-C", path, "-c", "user.email=t@example.com",
                "-c", "user.name=t", "commit", "-qm", "base",
            ],
            check=True,
        )
        if origin is None:
            origin = os.path.join(root, "remotes", "konflux-ci", "build-service.git")
            os.makedirs(os.path.dirname(origin), exist_ok=True)
            subprocess.run(
                ["git", "init", "--bare", "-q", "-b", "main", origin], check=True
            )
            subprocess.run(
                ["git", "-C", path, "remote", "add", "origin", origin], check=True
            )
            subprocess.run(
                ["git", "-C", path, "push", "-q", "origin", "main"], check=True
            )
        else:
            subprocess.run(
                ["git", "-C", path, "remote", "add", "origin", origin], check=True
            )
        return path

    def write(self, path, files):
        for name, text in files.items():
            target = os.path.join(path, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(text)

    def commit(self, path, message):
        subprocess.run(["git", "-C", path, "add", "-A"], check=True)
        subprocess.run(
            [
                "git", "-C", path, "-c", "user.email=t@example.com",
                "-c", "user.name=t", "commit", "-qm", message,
            ],
            check=True,
        )

    def read(self, path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def installed(self):
        return {path: "install wrote " + path for path in rendered()}

    def policy_applied(self):
        files, _ = keep_drift.apply_policy(
            rendered(),
            keep_drift.PolicyEntry(
                "konflux-ci/build-service",
                SHIM,
                runs_on="ubuntu-26.04",
                events=("issue_comment",),
            ),
        )
        return files

    def test_a_kept_difference_writes_only_what_the_policy_changed(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.installed())
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("leave-open", "kept-differences"))
            self.assertIn(
                "runs-on: ubuntu-26.04",
                self.read(os.path.join(checkout, SHIM)),
            )
            self.assertEqual(
                self.read(os.path.join(checkout, FORK)), "install wrote " + FORK
            )
            self.assertIn(SHIM, out.getvalue())

    def test_a_release_event_the_policy_excludes_is_reported(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, {SHIM: "install wrote " + SHIM})
            out = io.StringIO()
            keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: {SHIM: SHIM_TEXT},
                out=out.write,
            )
            self.assertIn("release event issues is not declared", out.getvalue())

    def test_an_equal_kept_tree_delivers_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.policy_applied())
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("close", "nothing-to-deliver"))
            self.assertEqual(
                self.read(os.path.join(checkout, SHIM)),
                self.policy_applied()[SHIM],
            )

    def test_a_pin_only_change_keeps_the_pull_request_open(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.policy_applied())
            self.write(checkout, {".fullsend/harness/review.yaml": "new pin\n"})
            self.commit(checkout, "move a pin")
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("leave-open", "kept-differences"))
            self.assertNotIn("applied the policy", out.getvalue())

    def test_an_install_deletion_keeps_the_pull_request_open(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.policy_applied())
            subprocess.run(
                ["git", "-C", checkout, "rm", "-q", POLLER], check=True
            )
            self.commit(checkout, "remove the poller")
            without_poller = {
                path: text for path, text in rendered().items() if path != POLLER
            }
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: without_poller,
                out=out.write,
            )
            self.assertEqual(decision, ("leave-open", "kept-differences"))
            self.assertFalse(os.path.exists(os.path.join(checkout, POLLER)))

    def test_a_checkout_for_another_repository_is_refused_before_writing(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(
                root,
                self.installed(),
                origin="https://github.com/konflux-ci/other.git",
            )
            before = self.read(os.path.join(checkout, SHIM))
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.keep_drift(
                    manifest,
                    "konflux-ci/build-service",
                    checkout,
                    render=lambda manifest, repo, checkout: rendered(),
                    out=lambda text: None,
                )
            self.assertEqual(self.read(os.path.join(checkout, SHIM)), before)

    def test_a_declared_file_is_restored_even_when_policy_matches_render(self):
        policy = """\
version: 1
repos:
    - name: konflux-ci/build-service
      file: .github/workflows/fullsend.yaml
      runs_on: ubuntu-26.04
      events: [issue_comment]
    - name: konflux-ci/build-service
      file: .github/workflows/prioritize.yml
      runner_image: ubuntu-24.04
"""
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root, policy=policy)
            checkout = self.checkout(root, self.installed())
            keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=lambda text: None,
            )
            self.assertIn(
                "runner_image: ubuntu-24.04",
                self.read(os.path.join(checkout, PRIORITIZE)),
            )

    def test_an_install_revert_restored_by_policy_delivers_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.policy_applied())
            self.write(checkout, rendered())
            self.commit(checkout, "install revert")
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("close", "nothing-to-deliver"))
            self.assertEqual(
                self.read(os.path.join(checkout, SHIM)),
                self.policy_applied()[SHIM],
            )

    def test_a_stale_local_base_is_not_used_to_close(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root, self.policy_applied())
            self.write(checkout, {".fullsend/harness/review.yaml": "upstream\n"})
            self.commit(checkout, "upstream moves")
            subprocess.run(
                ["git", "-C", checkout, "push", "-q", "origin", "main"], check=True
            )
            subprocess.run(
                ["git", "-C", checkout, "reset", "--hard", "-q", "HEAD~1"],
                check=True,
            )
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("leave-open", "kept-differences"))

    def test_a_repository_with_no_policy_entry_is_untouched(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root, policy=None, expected=None)
            checkout = self.checkout(root, self.policy_applied())
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                out=out.write,
            )
            self.assertEqual(decision, ("close", "nothing-to-deliver"))
            self.assertIn("no shim-policy entry", out.getvalue())

    def test_a_policy_lookup_ignores_repository_casing(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            entries = keep_drift.load_entries(
                manifest, "konflux-ci/BUILD-SERVICE"
            )
            self.assertEqual(entries[0].name, "konflux-ci/BUILD-SERVICE")

    def test_an_unreadable_manifest_is_cannot_keep(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.require_renderer(
                    os.path.join(root, "missing.yaml")
                )

    def test_an_unreadable_policy_is_cannot_keep(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root, policy=None, expected=None)
            with open(
                os.path.join(root, "shim-policy.yaml"), "wb"
            ) as handle:
                handle.write(b"\xff")
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.require_targets(
                    manifest, "konflux-ci/build-service", root
                )

    def test_a_shim_declaration_without_a_policy_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root, policy=None)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.load_entries(manifest, "konflux-ci/build-service")


class ResolveCommitTests(unittest.TestCase):
    SHA = "a" * 40

    class MissingLocal:
        def resolve_ref(self, tag):
            raise SystemExit("missing tag")

    def run_with(self, remote, present=0):
        def run(command, **kwargs):
            result = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            if "ls-remote" in command:
                result.stdout = remote
            elif "cat-file" in command:
                result.returncode = present
            return result

        return run

    def test_a_missing_local_tag_is_resolved_from_the_remote(self):
        remote = f"{self.SHA}\trefs/tags/v0.57.1^{{}}\n"
        self.assertEqual(
            keep_drift._resolve_commit(
                self.MissingLocal(), "v0.57.1", self.run_with(remote)
            ),
            self.SHA,
        )

    def test_a_resolved_commit_missing_locally_is_refused(self):
        remote = f"{self.SHA}\trefs/tags/v0.57.1^{{}}\n"
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift._resolve_commit(
                self.MissingLocal(), "v0.57.1", self.run_with(remote, present=1)
            )

    def test_an_unknown_tag_is_refused(self):
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift._resolve_commit(
                self.MissingLocal(), "v0.57.1", self.run_with("")
            )


class RendererArtifactTests(unittest.TestCase):
    def renderer_dir(self, root, name="bin", directory_mode=0o700, binary_mode=0o700):
        path = os.path.join(root, name)
        os.makedirs(path, mode=0o700)
        os.chmod(path, directory_mode)
        for name in ("config-renderer", "release-facts"):
            binary = os.path.join(path, name)
            with open(binary, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(binary, binary_mode)
        record = os.path.join(path, "fullsend-source-revision")
        with open(record, "w", encoding="utf-8") as handle:
            handle.write("a" * 40 + "\n")
        os.chmod(record, 0o600)
        return path

    def test_a_private_renderer_dir_passes(self):
        with tempfile.TemporaryDirectory() as root:
            keep_drift._verify_renderer_dir(self.renderer_dir(root))

    def test_a_directory_readable_by_others_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.renderer_dir(root, directory_mode=0o755)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift._verify_renderer_dir(path)

    def test_a_directory_writable_by_others_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.renderer_dir(root, directory_mode=0o777)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift._verify_renderer_dir(path)

    def test_a_binary_writable_by_others_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.renderer_dir(root, binary_mode=0o666)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift._verify_renderer_dir(path)

    def test_a_binary_without_execute_access_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.renderer_dir(root, binary_mode=0o600)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift._verify_renderer_dir(path)

    def test_a_symlinked_binary_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = self.renderer_dir(root)
            binary = os.path.join(path, "config-renderer")
            os.unlink(binary)
            os.symlink(os.path.join(path, "fullsend-source-revision"), binary)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift._verify_renderer_dir(path)

    def test_the_install_skips_an_incomplete_candidate(self):
        with tempfile.TemporaryDirectory() as root:
            incomplete = self.renderer_dir(root, name="incomplete")
            os.unlink(os.path.join(incomplete, "fullsend-source-revision"))
            complete = self.renderer_dir(root, name="complete")
            fake = type("Preview", (), {})()
            chosen = keep_drift._renderer_install(fake, [incomplete, complete])
            self.assertEqual(chosen, complete)
            self.assertEqual(
                fake.RENDERER_BINARY,
                os.path.join(complete, "config-renderer"),
            )


class EntryPointTests(unittest.TestCase):
    def test_the_script_uses_the_pinned_toolchain_and_reports_a_verdict(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = os.path.join(root, "repos.yaml")
            with open(manifest, "w", encoding="utf-8") as handle:
                handle.write("github:\n    fullsend_ref: v0.57.1\n")
            build = SimpleNamespace(destination=os.path.join(root, "toolchain"))
            out = io.StringIO()
            with mock.patch.object(
                fleet, "ensure", return_value=build
            ) as ensure, mock.patch.object(
                keep_drift,
                "keep_drift",
                return_value=("close", "nothing-to-deliver"),
            ) as decision, mock.patch("sys.stdout", out):
                code = keep_drift.main([manifest, "konflux-ci/x", root])
            self.assertEqual(code, 0)
            ensure.assert_called_once_with("v0.57.1", manifest)
            self.assertEqual(
                decision.call_args.kwargs["renderer_dir"], build.destination
            )
            self.assertIn(
                "keep-drift: repo=konflux-ci/x decision=close", out.getvalue()
            )


class WriteUpdatesTests(unittest.TestCase):
    def test_only_changed_files_are_written_and_nothing_is_deleted(self):
        with tempfile.TemporaryDirectory() as checkout:
            for path in (SHIM, POLLER, FORK):
                target = os.path.join(checkout, path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write("old " + path)
            out = io.StringIO()
            written = keep_drift.write_updates(
                checkout, {SHIM: "new shim", POLLER: "old poller"}, [SHIM], out=out.write
            )
            with open(os.path.join(checkout, SHIM), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "new shim")
            with open(os.path.join(checkout, POLLER), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "old " + POLLER)
            self.assertTrue(os.path.exists(os.path.join(checkout, FORK)))
            self.assertEqual(written, [SHIM])
            self.assertIn(SHIM, out.getvalue())

    def test_a_symlinked_destination_is_refused(self):
        with tempfile.TemporaryDirectory() as checkout:
            outside = tempfile.TemporaryDirectory()
            self.addCleanup(outside.cleanup)
            target = os.path.join(checkout, SHIM)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            victim = os.path.join(outside.name, "victim")
            with open(victim, "w", encoding="utf-8") as handle:
                handle.write("keep")
            os.symlink(victim, target)
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.write_updates(
                    checkout, {SHIM: "new"}, [SHIM], out=lambda text: None
                )
            with open(victim, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "keep")

    def test_a_parent_directory_symlink_outside_is_refused(self):
        with tempfile.TemporaryDirectory() as checkout:
            outside = tempfile.TemporaryDirectory()
            self.addCleanup(outside.cleanup)
            os.symlink(outside.name, os.path.join(checkout, ".github"))
            with self.assertRaises(keep_drift.CannotKeep):
                keep_drift.write_updates(
                    checkout, {SHIM: "new"}, [SHIM], out=lambda text: None
                )
            self.assertFalse(
                os.path.exists(os.path.join(outside.name, "workflows"))
            )

    def test_a_file_already_carrying_the_declared_bytes_is_not_written(self):
        with tempfile.TemporaryDirectory() as checkout:
            target = os.path.join(checkout, SHIM)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("declared")
            out = io.StringIO()
            written = keep_drift.write_updates(
                checkout, {SHIM: "declared"}, [SHIM], out=out.write
            )
            self.assertEqual(written, [])
            self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
