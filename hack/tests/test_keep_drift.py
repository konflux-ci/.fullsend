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
import sys
import tempfile
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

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
    def test_a_runner_policy_sets_every_parameterised_slot(self):
        entry = keep_drift.PolicyEntry("konflux-ci/build-service", "ubuntu-26.04")
        files, changed = keep_drift.apply_policy(rendered(), entry)
        self.assertIn("runner_image: ubuntu-26.04", files[SHIM])
        self.assertIn("runs-on: ubuntu-26.04", files[SHIM])
        self.assertEqual(files[POLLER].count("runner_image: ubuntu-26.04"), 2)
        self.assertIn("runner_image: ubuntu-26.04", files[PRIORITIZE])
        self.assertEqual(changed, [POLLER, SHIM, PRIORITIZE])

    def test_the_fork_stubs_literal_runner_is_not_a_slot(self):
        entry = keep_drift.PolicyEntry("konflux-ci/build-service", "ubuntu-26.04")
        files, changed = keep_drift.apply_policy(rendered(), entry)
        self.assertIn("runs-on: ubuntu-latest", files[FORK])
        self.assertNotIn(FORK, changed)

    def test_events_keep_only_the_declared_event_and_its_types(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/image-controller", events=("issue_comment",)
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

    def test_events_keep_the_managed_preamble(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/image-controller", events=("issue_comment",)
        )
        files, _ = keep_drift.apply_policy(rendered(), entry)
        self.assertTrue(files[SHIM].startswith("name: fullsend\n\n"))

    def test_a_repository_with_no_policy_entry_is_untouched(self):
        files, changed = keep_drift.apply_policy(rendered(), None)
        self.assertEqual(files, rendered())
        self.assertEqual(changed, [])

    def test_a_declared_event_the_release_does_not_map_is_an_error(self):
        entry = keep_drift.PolicyEntry(
            "konflux-ci/build-service", events=("workflow_run",)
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
        entry = keep_drift.PolicyEntry("konflux-ci/build-service", "ubuntu-26.04")
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: text}, entry)

    def test_a_runner_slot_of_unknown_shape_is_an_error(self):
        text = SHIM_TEXT.replace(
            "    runs-on: ubuntu-24.04", "    runs-on:"
        )
        entry = keep_drift.PolicyEntry("konflux-ci/build-service", "ubuntu-26.04")
        with self.assertRaises(keep_drift.CannotKeep):
            keep_drift.apply_policy({SHIM: text, POLLER: POLLER_TEXT}, entry)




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
    def manifest(self, root, policy=POLICY):
        path = os.path.join(root, "repos.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(MANIFEST)
        with open(os.path.join(root, "shim-policy.yaml"), "w", encoding="utf-8") as handle:
            handle.write(policy)
        with open(os.path.join(root, "expected-drift.yaml"), "w", encoding="utf-8") as handle:
            handle.write(EXPECTED)
        return path

    def checkout(self, root):
        path = os.path.join(root, "checkout")
        os.makedirs(path)
        for name in (SHIM, POLLER, FORK, PRIORITIZE):
            target = os.path.join(path, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("install wrote " + name)
        return path

    def test_a_kept_difference_writes_only_what_the_policy_changed(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root)
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                defaults=lambda checkout, files: {path: "same" for path in files},
                out=out.write,
            )
            self.assertEqual(decision, ("leave-open", "kept-differences"))
            self.assertIn("runner_image: ubuntu-26.04", open(os.path.join(checkout, SHIM)).read())
            self.assertEqual(
                open(os.path.join(checkout, FORK)).read(), "install wrote " + FORK
            )
            self.assertTrue(os.path.exists(os.path.join(checkout, FORK)))
            self.assertIn(SHIM, out.getvalue())

    def test_a_release_event_the_policy_excludes_is_reported(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            out = io.StringIO()
            keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                self.checkout(root),
                render=lambda manifest, repo, checkout: {SHIM: SHIM_TEXT},
                defaults=lambda checkout, files: dict(files),
                out=out.write,
            )
            self.assertIn("release event issues is not declared", out.getvalue())

    def test_an_equal_kept_render_delivers_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            manifest = self.manifest(root)
            checkout = self.checkout(root)
            files, _ = keep_drift.apply_policy(
                rendered(),
                keep_drift.PolicyEntry(
                    "konflux-ci/build-service", "ubuntu-26.04", ("issue_comment",)
                ),
            )
            out = io.StringIO()
            decision = keep_drift.keep_drift(
                manifest,
                "konflux-ci/build-service",
                checkout,
                render=lambda manifest, repo, checkout: rendered(),
                defaults=lambda checkout, default_files: dict(files),
                out=out.write,
            )
            self.assertEqual(decision, ("close", "nothing-to-deliver"))
            self.assertEqual(
                open(os.path.join(checkout, SHIM)).read(), "install wrote " + SHIM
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
