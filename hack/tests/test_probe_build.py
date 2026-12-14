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
BASE = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else None


class ProbeBuildTests(unittest.TestCase):
    def tempdir(self):
        return tempfile.TemporaryDirectory(dir=BASE)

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
        with self.tempdir() as root:
            outdir = os.path.join(root, "bin")
            os.makedirs(outdir)
            os.chmod(outdir, 0o755)
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not private", result.stderr)
            self.assertEqual(stat.S_IMODE(os.stat(outdir).st_mode), 0o755)

    def test_a_trailing_slash_is_refused(self):
        with self.tempdir() as root:
            env = dict(
                os.environ,
                OUT=os.path.join(root, "bin", "probes") + "/",
                FULLSEND_SRC=os.path.join(root, "missing"),
            )
            result = subprocess.run(
                ["bash", BUILD, "v0.57.1", "v0.57.1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("must not end in /", result.stderr)

    def test_a_newline_in_the_output_path_is_refused(self):
        with self.tempdir() as root:
            env = dict(
                os.environ,
                OUT=os.path.join(root, "bin", "probes\n"),
                FULLSEND_SRC=os.path.join(root, "missing"),
            )
            result = subprocess.run(
                ["bash", BUILD, "v0.57.1", "v0.57.1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("must not contain newlines", result.stderr)

    def test_a_custom_output_basename_is_refused(self):
        with self.tempdir() as root:
            outdir = os.path.join(root, "bin")
            os.makedirs(outdir)
            env = dict(
                os.environ,
                OUT=os.path.join(outdir, "custom-probes"),
                FULLSEND_SRC=os.path.join(root, "missing"),
            )
            result = subprocess.run(
                ["bash", BUILD, "v0.57.1", "v0.57.1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("must end in /probes", result.stderr)

    def test_a_symlinked_ancestor_is_refused(self):
        with self.tempdir() as root:
            real = os.path.join(root, "real")
            os.makedirs(real)
            link = os.path.join(root, "link")
            os.symlink(real, link)
            outdir = os.path.join(link, "bin")
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("is a symlink", result.stderr)
            self.assertFalse(os.path.exists(os.path.join(real, "bin")))

    def test_a_shared_non_sticky_parent_is_refused(self):
        with self.tempdir() as root:
            shared = os.path.join(root, "shared")
            os.makedirs(shared)
            os.chmod(shared, 0o777)
            outdir = os.path.join(shared, "bin")
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("shared and not sticky", result.stderr)
            self.assertFalse(os.path.exists(outdir))

    def test_a_new_output_directory_is_created_private(self):
        with self.tempdir() as root:
            outdir = os.path.join(root, "new", "bin")
            result = self.run_build(outdir, os.path.join(root, "missing"))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(stat.S_IMODE(os.stat(outdir).st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
