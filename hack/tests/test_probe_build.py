"""Tests for the probe builder's output-directory guard.

The builder may create its own private directory, but it must never change the
mode of an existing directory an operator shares with other tools.
"""

import os
import stat
import subprocess
import tempfile
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(HACK, "probes", "build.sh")


class ProbeBuildTests(unittest.TestCase):
    def run_build(self, outdir, src):
        env = dict(
            os.environ,
            OUT=os.path.join(outdir, "probes"),
            FULLSEND_SRC=src,
        )
        return subprocess.run(
            ["bash", BUILD, "v0.57.1", "v0.57.1"],
            env=env,
            capture_output=True,
            text=True,
        )

    def test_an_existing_non_private_directory_is_refused_and_unchanged(self):
        with tempfile.TemporaryDirectory() as root:
            outdir = os.path.join(root, "bin")
            os.makedirs(outdir)
            os.chmod(outdir, 0o755)
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not private", result.stderr)
            self.assertEqual(stat.S_IMODE(os.stat(outdir).st_mode), 0o755)

    def test_a_new_output_directory_is_created_private(self):
        with tempfile.TemporaryDirectory() as root:
            outdir = os.path.join(root, "new", "bin")
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(stat.S_IMODE(os.stat(outdir).st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
