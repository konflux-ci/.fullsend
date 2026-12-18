"""Tests for `fleet health`: the three checks over unmanaged files.

The checks are pure — `health_findings` maps {path: text} to findings — so no
case here needs a token or the network. `cmd_health` is exercised with an
injected reader; the reader itself is exercised against the two GitHub calls
it makes, so "a read that fails is exit 2" is proved without the forge.
"""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import yaml

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import fleet  # noqa: E402

CONFIG = ".fullsend/config.yaml"
HARNESS = ".fullsend/harness/review.yaml"
WORKFLOW = ".github/workflows/prioritize.yaml"
SHA = "4" * 40

REGISTERED = "agents:\n  - source: harness/review.yaml\n"
WITH_A_BASE = "name: review\nbase: v0.57.1\n"
# A comment-only file with YAML that does not parse inside the comment: the
# check reads the text, so this must be a finding and never a parse error.
COMMENT_ONLY = (
    "# retired: the installer writes prioritize.yml now\n"
    "# on: [pull_request\n"
)
USES = "    uses: fullsend-ai/fullsend/.github/workflows/build.yaml"
BARE_MAIN = f"{USES}@main\n"
PINNED_SHA = f"{USES}@{SHA}  # v0.59.0\n"
PINNED_TAG = f"{USES}@v0.59.0\n"
SHORT_SHA = f"{USES}@abc1234  # v0.59.0\n"

MANIFEST = """\
version: 1
github:
  fullsend_ref: v0.57.1
  repos:
    - name: konflux-ci/x
    - name: konflux-ci/y
"""


def paths(findings):
    return [finding.path for finding in findings]


class OrphanHarnessTests(unittest.TestCase):
    def test_a_source_without_a_name_registers_its_harness(self):
        """The DerivedName case that made clamav's harness look invisible."""
        findings = fleet.health_findings({CONFIG: REGISTERED, HARNESS: WITH_A_BASE})
        self.assertEqual(findings, [])

    def test_a_name_that_differs_from_its_source_still_registers_that_source(self):
        config = "agents:\n  - name: reviewer\n    source: harness/review.yaml\n"
        findings = fleet.health_findings({CONFIG: config, HARNESS: WITH_A_BASE})
        self.assertEqual(findings, [])

    def test_a_harness_no_agent_registers_is_named(self):
        findings = fleet.health_findings({CONFIG: "agents: []\n", HARNESS: WITH_A_BASE})
        self.assertEqual(paths(findings), [HARNESS])
        self.assertEqual(findings[0].reason, "orphan-harness")

    def test_a_harness_without_a_base_pin_is_not_this_check_s(self):
        files = {CONFIG: "agents: []\n", HARNESS: "name: review\n"}
        self.assertEqual(fleet.health_findings(files), [])

    def test_a_yml_harness_is_read_as_the_pin_step_reads_it(self):
        path = ".fullsend/harness/review.yml"
        findings = fleet.health_findings({path: WITH_A_BASE})
        self.assertEqual(paths(findings), [path])

    def test_a_harness_that_does_not_parse_names_the_file(self):
        with self.assertRaises(yaml.YAMLError) as caught:
            fleet.health_findings({HARNESS: "base: [unclosed\n"})
        self.assertIn(HARNESS, str(caught.exception))

    def test_a_config_that_is_not_there_registers_nothing(self):
        findings = fleet.health_findings({HARNESS: WITH_A_BASE})
        self.assertEqual(paths(findings), [HARNESS])

    def test_a_config_that_is_not_a_mapping_cannot_be_judged(self):
        for text in ("[1]\n", "hello\n", "[]\n", "42\n"):
            with self.subTest(text=text):
                with self.assertRaises(fleet.CannotRun):
                    fleet.health_findings({CONFIG: text, HARNESS: WITH_A_BASE})


class WorkflowTests(unittest.TestCase):
    def test_a_workflow_that_is_entirely_comments_is_a_finding(self):
        findings = fleet.health_findings({WORKFLOW: COMMENT_ONLY})
        self.assertEqual(paths(findings), [WORKFLOW])
        self.assertEqual(findings[0].reason, "comment-only-workflow")

    def test_a_workflow_that_pins_a_branch_cannot_be_attributed(self):
        findings = fleet.health_findings({WORKFLOW: BARE_MAIN})
        self.assertEqual(paths(findings), [WORKFLOW])
        self.assertEqual(findings[0].reason, "unattributable-ref")
        self.assertIn("build.yaml@main", findings[0].detail)

    def test_a_sha_with_its_release_tag_comment_is_attributed(self):
        self.assertEqual(fleet.health_findings({WORKFLOW: PINNED_SHA}), [])

    def test_a_sha_without_a_tag_comment_cannot_be_attributed(self):
        text = PINNED_SHA.replace("  # v0.59.0", "")
        findings = fleet.health_findings({WORKFLOW: text})
        self.assertEqual(
            [finding.reason for finding in findings], ["unattributable-ref"]
        )

    def test_a_release_tag_or_an_attributed_short_sha_is_clean(self):
        self.assertEqual(fleet.health_findings({WORKFLOW: PINNED_TAG}), [])
        self.assertEqual(fleet.health_findings({WORKFLOW: SHORT_SHA}), [])

    def test_a_branch_is_not_attributed_by_a_tag_comment(self):
        text = f"{USES}@main  # v0.59.0\n"
        findings = fleet.health_findings({WORKFLOW: text})
        self.assertEqual(
            [finding.reason for finding in findings], ["unattributable-ref"]
        )

    def test_an_empty_or_blank_workflow_is_a_finding(self):
        for text in ("", "  \n\n"):
            with self.subTest(text=text):
                findings = fleet.health_findings({WORKFLOW: text})
                self.assertEqual(
                    [finding.reason for finding in findings],
                    ["comment-only-workflow"],
                )

    def test_a_workflow_naming_no_fullsend_reference_is_clean(self):
        text = "name: mine\non: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
        self.assertEqual(fleet.health_findings({WORKFLOW: text}), [])


class EmptyRepositoryTests(unittest.TestCase):
    def test_nothing_read_is_clean(self):
        self.assertEqual(fleet.health_findings({}), [])


class ReaderTests(unittest.TestCase):
    ROOT = "https://api.github.com/repos/konflux-ci/x/contents/"

    def test_contents_the_token_cannot_see_are_cannot_run(self):
        seen = []

        def listing(url, token):
            seen.append(url)
            return None

        with mock.patch.object(fleet, "github_json", listing):
            with self.assertRaises(fleet.CannotRun):
                fleet.read_unmanaged("konflux-ci/x", "token")
        # The root listing is the only probe: metadata alone can be visible
        # while Contents are not, and that must not read clean.
        self.assertEqual(seen, [self.ROOT])

    def test_the_config_and_both_directories_are_read(self):
        def listing(url, token):
            if url == self.ROOT:
                return [{"name": ".fullsend"}, {"name": ".github"}]
            if url.endswith("/contents/.fullsend/harness"):
                return [{"name": "review.yaml"}]
            if url.endswith("/contents/.github/workflows"):
                return [{"name": "prioritize.yaml"}, {"name": "notes.txt"}]
            raise AssertionError(url)

        def raw(repo, path, token):
            return {
                CONFIG: REGISTERED,
                HARNESS: WITH_A_BASE,
                WORKFLOW: BARE_MAIN,
            }[path]

        with mock.patch.object(fleet, "github_json", listing), mock.patch.object(
            fleet, "read_contents", raw
        ):
            files = fleet.read_unmanaged("konflux-ci/x", "token")
        self.assertEqual(sorted(files), [CONFIG, HARNESS, WORKFLOW])

    def test_a_listed_file_that_cannot_be_read_is_cannot_run(self):
        def listing(url, token):
            if url == self.ROOT:
                return [{"name": ".fullsend"}]
            if url.endswith("/contents/.fullsend/harness"):
                return [{"name": "review.yaml"}]
            return None

        with mock.patch.object(fleet, "github_json", listing), mock.patch.object(
            fleet, "read_contents", return_value=None
        ):
            with self.assertRaises(fleet.CannotRun):
                fleet.read_unmanaged("konflux-ci/x", "token")

    def test_a_missing_directory_is_empty_not_a_failure(self):
        def listing(url, token):
            if url == self.ROOT:
                return [{"name": "README.md"}]
            return None

        with mock.patch.object(fleet, "github_json", listing), mock.patch.object(
            fleet, "read_contents", return_value=None
        ):
            self.assertEqual(fleet.read_unmanaged("konflux-ci/x", "token"), {})

    def test_a_listing_at_the_api_limit_is_cannot_run(self):
        def listing(url, token):
            if url == self.ROOT:
                return [{"name": ".fullsend"}]
            if url.endswith("/contents/.fullsend/harness"):
                return [{"name": f"a{i}.yaml"} for i in range(1000)]
            return None

        with mock.patch.object(fleet, "github_json", listing), mock.patch.object(
            fleet, "read_contents", return_value=None
        ):
            with self.assertRaises(fleet.CannotRun):
                fleet.read_unmanaged("konflux-ci/x", "token")

    def test_a_path_with_a_delimiter_is_encoded(self):
        self.assertEqual(
            fleet.contents_url("konflux-ci/x", ".github/workflows/a#b.yml"),
            "https://api.github.com/repos/konflux-ci/x/contents/"
            ".github/workflows/a%23b.yml",
        )


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = os.path.join(self.tmp.name, "repos.yaml")
        with open(self.manifest, "w", encoding="utf-8") as handle:
            handle.write(MANIFEST)

    def whoami(self, run):
        return fleet.Identity("tester"), "token"

    def health(self, read, repos=None, manifest=None):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fleet.cmd_health(
                manifest or self.manifest,
                repos,
                operator=self.whoami,
                out=print,
                read=read,
            )
        return code, out

    def manifest_file(self, text):
        name = f"repos-{len(os.listdir(self.tmp.name))}.yaml"
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def test_a_coherent_repository_reports_clean_at_zero(self):
        with mock.patch.object(
            fleet, "ensure", side_effect=AssertionError("a toolchain was built")
        ):
            code, out = self.health(
                lambda repo, token: {CONFIG: REGISTERED, HARNESS: WITH_A_BASE},
                ["konflux-ci/x"],
            )
        self.assertEqual(code, 0)
        self.assertIn("health: repo=konflux-ci/x clean", out.getvalue())

    def test_a_finding_is_one_line_naming_the_file_and_exit_1(self):
        code, out = self.health(
            lambda repo, token: {CONFIG: "agents: []\n", HARNESS: WITH_A_BASE},
            ["konflux-ci/x"],
        )
        self.assertEqual(code, 1)
        self.assertIn(
            f"health: repo=konflux-ci/x problems=1 file={HARNESS} "
            "reason=orphan-harness",
            out.getvalue(),
        )

    def test_every_finding_for_one_repository_is_one_line(self):
        code, out = self.health(
            lambda repo, token: {
                CONFIG: "agents: []\n",
                HARNESS: WITH_A_BASE,
                WORKFLOW: BARE_MAIN,
            },
            ["konflux-ci/x"],
        )
        self.assertEqual(code, 1)
        lines = [
            line
            for line in out.getvalue().splitlines()
            if line.startswith("health: ")
        ]
        self.assertEqual(len(lines), 1, out.getvalue())
        self.assertIn("problems=2", lines[0])
        self.assertIn(HARNESS, lines[0])
        self.assertIn(WORKFLOW, lines[0])

    def test_no_repository_named_checks_every_declared_one(self):
        seen = []

        def read(repo, token):
            seen.append(repo)
            return {}

        code, _ = self.health(read)
        self.assertEqual(code, 0)
        self.assertEqual(seen, ["konflux-ci/x", "konflux-ci/y"])

    def test_a_read_that_fails_is_exit_2_never_clean(self):
        def unreadable(repo, token):
            raise fleet.CannotRun("GitHub API HTTP 403")

        code, out = self.health(unreadable, ["konflux-ci/x"])
        self.assertEqual(code, 2)
        self.assertIn("health: repo=konflux-ci/x could-not-check", out.getvalue())
        self.assertNotIn("clean", out.getvalue())

    def test_one_unreadable_repository_keeps_the_whole_run_off_clean(self):
        def half(repo, token):
            if repo == "konflux-ci/y":
                raise fleet.CannotRun("GitHub API HTTP 403")
            return {}

        code, out = self.health(half)
        self.assertEqual(code, 2)
        self.assertIn("health: repo=konflux-ci/x clean", out.getvalue())
        self.assertIn("health: repo=konflux-ci/y could-not-check", out.getvalue())

    def test_a_manifest_without_a_ref_is_exit_2_and_reads_nothing(self):
        path = self.manifest_file(
            "version: 1\ngithub:\n  repos:\n    - name: konflux-ci/x\n"
        )
        code, out = self.health(
            lambda repo, token: self.fail(f"read {repo}"), manifest=path
        )
        self.assertEqual(code, 2)
        self.assertIn("github.fullsend_ref is missing", out.getvalue())

    def test_a_config_that_is_not_a_mapping_is_could_not_check(self):
        code, out = self.health(
            lambda repo, token: {CONFIG: "[1]\n", HARNESS: WITH_A_BASE},
            ["konflux-ci/x"],
        )
        self.assertEqual(code, 2)
        self.assertIn("not a mapping", out.getvalue())
        self.assertIn("could-not-check", out.getvalue())

    def test_a_wildcard_declaration_needs_named_repositories(self):
        path = self.manifest_file(
            "version: 1\ngithub:\n  fullsend_ref: v0.57.1\n  repos:\n"
            "    - name: konflux-ci/*\n"
        )
        code, out = self.health(
            lambda repo, token: self.fail(f"read {repo}"), manifest=path
        )
        self.assertEqual(code, 2)
        self.assertIn("is a pattern", out.getvalue())
        code, out = self.health(lambda repo, token: {}, ["konflux-ci/x"], path)
        self.assertEqual(code, 0, out.getvalue())

    def test_a_repository_the_manifest_does_not_declare_is_exit_2(self):
        code, out = self.health(lambda repo, token: {}, ["konflux-ci/other"])
        self.assertEqual(code, 2)
        self.assertIn("not declared", out.getvalue())
