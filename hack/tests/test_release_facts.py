"""The release facts, characterised against the Python they replaced.

`release-facts managed-paths` answers what `fullsend_ownership.managed_paths`
and `TEMPLATE_DESTINATIONS` answered, `sandbox-image` what
`fleet.resolve_sandbox_image` answered, and `schema-fields` what
`fleet.schema_fields` answered. The expected answers below were captured from
those symbols at the pinned release before they were deleted. `schema-fields`
is the ticket's correction rather than a translation: it reports the keys the
manifest structs declare, so it sees fields declared outside the two files the
regex scraped and does not report a deprecated key the structs do not declare;
those two consequences are asserted below.

Where `go` or a release checkout is absent the test skips; `fleet-pin`
produces the toolchain and runs it. A program that will not build is a
failure, not a skip, exactly as for the renderer's characterisation.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(HACK)
sys.path.insert(0, HACK)

import fleet  # noqa: E402

MANIFEST = os.path.join(ROOT, "manifests", "konflux-ci", "repos.yaml")
TAG = fleet.read_manifest_ref(MANIFEST)
CONFIG = ".fullsend/config.yaml"
POLLER = ".github/workflows/fullsend-poll-jira.yml"
SHIM = ".github/workflows/fullsend.yaml"
FORK = ".github/workflows/fullsend-fork-pr.yaml"
THIN = ".github/workflows/prioritize.yml"


def release_checkout():
    """`(checkout, commit)` for the pinned release, or skip the test."""
    source = os.path.expanduser(
        os.environ.get("FULLSEND_SRC", "~/Projects/cve-rollout/sources/fullsend")
    )
    if os.path.isdir(source):
        resolved = subprocess.run(
            ["git", "-C", source, "rev-parse", "--verify", f"{TAG}^{{commit}}"],
            capture_output=True,
            text=True,
        )
        if resolved.returncode == 0:
            return source, resolved.stdout.strip()
    try:
        build = fleet.ensure(TAG, MANIFEST, out=lambda *args: None)
    except fleet.CannotRun as exc:
        raise unittest.SkipTest(f"no {TAG} release checkout: {exc}") from None
    return build.source, build.revision


@unittest.skipUnless(shutil.which("go"), "needs go to build release-facts")
class ReleaseFactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        source, commit = release_checkout()
        tree = os.path.join(cls.tmp.name, "source")
        cloned = subprocess.run(
            ["git", "clone", "--quiet", "--shared", "--no-checkout", source, tree],
            capture_output=True,
            text=True,
        )
        checked = subprocess.run(
            ["git", "-C", tree, "checkout", "--quiet", "--detach", commit],
            capture_output=True,
            text=True,
        )
        if cloned.returncode or checked.returncode:
            raise unittest.SkipTest(
                f"cannot check out {commit}: {cloned.stderr}{checked.stderr}"
            )
        staging = os.path.join(cls.tmp.name, "toolchain")
        os.makedirs(staging, mode=0o700)
        fleet._build_programs(fleet.run_command, staging, tree, commit)
        cls.tree = tree
        cls.facts = os.path.join(staging, "release-facts")

    def answer(self, *args):
        result = subprocess.run(
            [self.facts, *args], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_managed_paths_are_the_ones_the_python_reported(self):
        # Captured from fullsend_ownership.managed_paths("HEAD") at the pin.
        expected = [CONFIG, POLLER, SHIM, THIN]
        if os.path.exists(
            os.path.join(
                self.tree,
                "internal/scaffold/fullsend-repo/templates/fork-pr-per-repo.yaml",
            )
        ):
            # A pin that ships the stub template installs the stub.
            expected.insert(1, FORK)
        self.assertEqual(self.answer("managed-paths").splitlines(), expected)

    def test_the_sandbox_image_is_the_release_constant(self):
        # Captured from fleet.resolve_sandbox_image(checkout) at the pin.
        image = self.answer("sandbox-image").strip()
        self.assertRegex(
            image,
            r"^ghcr\.io/fullsend-ai/fullsend-sandbox@sha256:[0-9a-f]{64}$",
        )
        source = os.path.join(self.tree, "internal", "config", "config.go")
        with open(source, encoding="utf-8") as handle:
            self.assertIn(f'DefaultSandboxImage = "{image}"', handle.read())

    def test_every_key_our_manifests_use_is_a_manifest_field(self):
        fields = set(self.answer("schema-fields").split())
        used = set()

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    used.add(str(key))
                    if key == "harness":
                        # An agents entry's harness: block (ADR 0162) is
                        # harness YAML, not manifest fields; the installer's
                        # own loader validates it. Record the key, do not
                        # descend into harness field names.
                        continue
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        for name in os.listdir(os.path.join(ROOT, "manifests", "konflux-ci")):
            path = os.path.join(ROOT, "manifests", "konflux-ci", name, "repos.yaml")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as handle:
                    walk(yaml.safe_load(handle))
        self.assertEqual(sorted(used - fields), [])

    def test_the_fields_come_from_the_structs_not_two_files(self):
        fields = self.answer("schema-fields").split()
        # The regex over internal/repos/manifest.go and
        # internal/config/config.go could not see this key: its type is
        # declared elsewhere. Reflection reaches it.
        self.assertIn("messages_auth_header", fields)
        # It also harvested this key from config.go; the structs do not
        # declare it (the legacy block is converted on parse), so it is not a
        # manifest field and reflection does not report it.
        self.assertNotIn("create_issues", fields)


if __name__ == "__main__":
    unittest.main()
