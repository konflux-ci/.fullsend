"""The renderer, characterised against the program it replaced.

`fixtures/config-renderer/probes-main.go` is `hack/probes/main.go` as it stood
before the rename. It is built from the release the fleet pins, exactly as the
renderer is, and both are asked the same questions: for every subcommand the
surviving program answers, the old one must print the same bytes.

Nothing here freezes a release. Both programs build against whatever
`github.fullsend_ref` the manifest names, so bumping the pin compares them at
the new release instead of leaving the test behind. The fixture program only
has to keep compiling while the characterisation is worth having; when a
release retires the APIs it uses, delete it and this file together. A renderer
that will not build is a failure, not a skip. Where `go` or a release checkout
is absent the test skips; `fleet-pin` produces the toolchain and runs it.
"""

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
import fullsend_ownership  # noqa: E402

OLD_SOURCE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "fixtures",
    "config-renderer",
    "probes-main.go",
)
MANIFEST = os.path.join(ROOT, "manifests", "konflux-ci", "build", "repos.yaml")
REPO = "konflux-ci/build-service"
INSTALL = ".github/workflows/prioritize.yml"
TAG = fleet.read_manifest_ref(MANIFEST)


def release_checkout():
    """`(checkout, commit)` for the pinned release, or skip the test."""
    source = os.path.expanduser(
        os.environ.get("FULLSEND_SRC", fullsend_ownership.DEFAULT_FULLSEND_SRC)
    )
    if os.path.isdir(source):
        resolved = subprocess.run(
            ["git", "-C", source, "rev-parse", "--verify",
             f"{TAG}^{{commit}}"],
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


@unittest.skipUnless(shutil.which("go"), "needs go to build the renderer")
class RendererBytesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        source, commit = release_checkout()
        cls.commit = commit
        tree = os.path.join(cls.tmp.name, "source")
        cloned = subprocess.run(
            ["git", "clone", "--quiet", "--shared", "--no-checkout",
             source, tree],
            capture_output=True,
            text=True,
        )
        if cloned.returncode != 0:
            raise unittest.SkipTest(f"cannot clone {source}: {cloned.stderr}")
        checked = subprocess.run(
            ["git", "-C", tree, "checkout", "--quiet", "--detach", commit],
            capture_output=True,
            text=True,
        )
        if checked.returncode != 0:
            raise unittest.SkipTest(
                f"cannot check out {commit}: {checked.stderr}"
            )
        staging = os.path.join(cls.tmp.name, "toolchain")
        os.makedirs(staging, mode=0o700)
        fleet._build_programs(fleet.run_command, staging, tree, commit)
        cls.renderer = os.path.join(staging, "config-renderer")
        cls.previous = cls.build_previous(tree, staging)

    @classmethod
    def build_previous(cls, tree, staging):
        """The pre-rename program, built the way it was built then."""
        target = os.path.join(tree, "cmd", "probes")
        os.makedirs(target, exist_ok=True)
        shutil.copyfile(OLD_SOURCE, os.path.join(target, "main.go"))
        binary = os.path.join(staging, "probes")
        built = fleet.run_command(
            ["go", "build", "-o", binary, "./cmd/probes"], cwd=tree
        )
        if built.returncode != 0:
            raise AssertionError(
                "the pre-rename program no longer builds against "
                f"{TAG}; retire it and this test together: "
                + built.stderr.strip()
            )
        return binary

    def run_binary(self, binary, *args):
        return subprocess.run(
            [binary, *args], capture_output=True, text=True
        )

    def test_every_subcommand_prints_what_it_printed_before(self):
        cases = {
            "render": ("render", MANIFEST, REPO),
            "shim": ("shim", self.commit, TAG),
            "template": ("template", INSTALL, INSTALL, self.commit, TAG),
            "poll": ("poll", self.commit, TAG, "0", "0"),
        }
        for name, args in cases.items():
            with self.subTest(subcommand=name):
                previous = self.run_binary(self.previous, *args)
                self.assertEqual(previous.returncode, 0, previous.stderr)
                self.assertTrue(previous.stdout, f"{name} printed nothing")
                current = self.run_binary(self.renderer, *args)
                self.assertEqual(current.returncode, 0, current.stderr)
                self.assertEqual(current.stdout, previous.stdout)

    def test_the_dropped_subcommands_are_gone(self):
        for dropped in (
            ("scaffold", INSTALL, self.commit, TAG),
            ("validate", MANIFEST),
        ):
            with self.subTest(subcommand=dropped[0]):
                out = self.run_binary(self.renderer, *dropped)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("unknown subcommand", out.stderr)


DELETED = (
    "hack/probes",
    "cmd/probes",
    "probes/build.sh",
    "config-drift.py",
    "release-subset.py",
    "probes-source-revision",
    "test_probe_build",
)
# `.github/` is out of this ticket's reach, and this file names the markers.
EXCLUDED = (".github/", "hack/tests/test_config_renderer.py")


class DeletedSurfaceTests(unittest.TestCase):
    def test_no_tracked_file_names_the_deleted_surface(self):
        listed = subprocess.run(
            ["git", "-C", ROOT, "ls-files"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        offenders = []
        for name in listed:
            if name.startswith(EXCLUDED):
                continue
            try:
                path = os.path.join(ROOT, name)
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
            except (OSError, UnicodeDecodeError):
                continue
            offenders.extend(
                f"{name}: {marker}" for marker in DELETED if marker in text
            )
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
