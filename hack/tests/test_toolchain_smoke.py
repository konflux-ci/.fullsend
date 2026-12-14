"""The real release, end to end: verify it, then run it.

Skipped where `cosign` or `go` is not installed; CI installs both, so the
pipeline proves the recipe against the pinned release on every run.
"""

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(HACK)
sys.path.insert(0, HACK)

import fleet  # noqa: E402


def pinned_manifest():
    paths = sorted(
        glob.glob(os.path.join(ROOT, "manifests", "*", "repos.yaml"))
        + glob.glob(os.path.join(ROOT, "manifests", "*", "*", "repos.yaml"))
    )
    if not paths:
        raise unittest.SkipTest("no manifest to name a release")
    return paths[0]


@unittest.skipUnless(
    shutil.which("cosign") and shutil.which("go"),
    "needs cosign and go to download and verify a release",
)
class ReleaseSmokeTests(unittest.TestCase):
    def setUp(self):
        self.saved = (
            fleet.BUILD_ROOT,
            os.environ.get("FULLSEND_SRC"),
            os.environ.get("GITHUB_ENV"),
            os.environ.get("GITHUB_OUTPUT"),
        )
        self.addCleanup(self.restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fleet.BUILD_ROOT = os.path.join(self.tmp.name, "cache")
        os.environ.pop("GITHUB_ENV", None)
        os.environ.pop("GITHUB_OUTPUT", None)

    def restore(self):
        build_root, source, github_env, github_output = self.saved
        fleet.BUILD_ROOT = build_root
        for name, value in (
            ("FULLSEND_SRC", source),
            ("GITHUB_ENV", github_env),
            ("GITHUB_OUTPUT", github_output),
        ):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_the_pinned_release_verifies_and_runs(self):
        manifest = pinned_manifest()
        ref = fleet.read_manifest_ref(manifest)
        build = fleet.ensure(ref, manifest, out=lambda *args: None)
        result = subprocess.run(
            [build.fullsend, "--version"], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), f"fullsend version {ref.lstrip('v')}"
        )


if __name__ == "__main__":
    unittest.main()
