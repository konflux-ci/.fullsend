"""Tests for the preview's plan: which managed files to render or remove.

The seam is `plan(managed, rendered_config, present)`, which returns one
`(path, action)` entry per path the preview must act on. Actions are
`render`, `remove`, and `leave alone`. Expected plans come from the release's
rules, never from running the planner again.

`failure_message(cmd, out)` is the other seam: the record of a failed probe
run, which keeps every byte of stderr.
"""

import importlib.util
import os
import subprocess
import sys
import unittest
from unittest import mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

_spec = importlib.util.spec_from_file_location(
    "preview_change", os.path.join(HACK, "probes", "preview-change.py")
)
preview = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preview)

CONFIG = ".fullsend/config.yaml"
FORK = ".github/workflows/fullsend-fork-pr.yaml"
POLLER = ".github/workflows/fullsend-poll-jira.yml"
SHIM = ".github/workflows/fullsend.yaml"
PRIORITIZE = ".github/workflows/prioritize.yml"

MANAGED = [CONFIG, FORK, POLLER, SHIM, PRIORITIZE]
PRE_FORK = [CONFIG, POLLER, SHIM, PRIORITIZE]

POLL_OFF = """\
version: '1'
tracker:
  github:
    allowed_targets:
      repos: []
"""
POLL_ON = """\
version: '1'
tracker:
  jira:
    base_url: https://example.atlassian.net
    project: KFLUX
    poll:
      enabled: true
"""
OWNED_POLLER = "---\n# fullsend-component: jira-poll\nname: poll\n"
UNMARKED_POLLER = "---\nname: my own poller\n"


class PlanTests(unittest.TestCase):
    def test_a_v058_pin_with_polling_off_renders_the_four_unconditional_files(self):
        self.assertEqual(
            preview.plan(MANAGED, POLL_OFF, {}),
            [
                (CONFIG, "render"),
                (FORK, "render"),
                (SHIM, "render"),
                (PRIORITIZE, "render"),
            ],
        )

    def test_polling_enabled_plans_the_poller(self):
        self.assertIn((POLLER, "render"), preview.plan(MANAGED, POLL_ON, {}))

    def test_polling_disabled_plans_the_owned_pollers_removal(self):
        self.assertEqual(
            preview.plan(MANAGED, POLL_OFF, {POLLER: OWNED_POLLER}),
            [
                (CONFIG, "render"),
                (FORK, "render"),
                (POLLER, "remove"),
                (SHIM, "render"),
                (PRIORITIZE, "render"),
            ],
        )

    def test_an_unmarked_poller_is_left_alone_when_polling_is_disabled(self):
        self.assertIn(
            (POLLER, "leave alone"),
            preview.plan(MANAGED, POLL_OFF, {POLLER: UNMARKED_POLLER}),
        )

    def test_an_unmarked_poller_is_left_alone_when_polling_is_enabled(self):
        self.assertIn(
            (POLLER, "leave alone"),
            preview.plan(MANAGED, POLL_ON, {POLLER: UNMARKED_POLLER}),
        )

    def test_a_pre_fork_pin_never_plans_the_fork_stub(self):
        self.assertEqual(
            preview.plan(PRE_FORK, POLL_OFF, {}),
            [(CONFIG, "render"), (SHIM, "render"), (PRIORITIZE, "render")],
        )


class ProbeFailureTests(unittest.TestCase):
    def test_a_failed_probe_keeps_every_character_of_stderr(self):
        stderr = (
            "probes: rendering konflux-ci/x: cannot render the managed "
            "configuration: " + "x" * 300 + "\n"
            "  .fullsend/config.yaml: tracker.jira.poll: unknown field poll\n"
        )
        failed = subprocess.CompletedProcess(["probes"], 1, "", stderr)
        with mock.patch.object(preview.subprocess, "run", return_value=failed):
            with self.assertRaises(SystemExit) as raised:
                preview.run(["probes", "render"])
        self.assertIn(
            "tracker.jira.poll: unknown field poll", str(raised.exception.code)
        )
        self.assertIn(stderr.strip(), str(raised.exception.code))


if __name__ == "__main__":
    unittest.main()
