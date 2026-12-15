"""The build script's ref resolution, tested through the script itself.

`--ref` names a release tag; without it the manifest's own fullsend_ref
wins. Git and Go are shims on PATH, so no test reaches the network or builds
the real CLI.
"""

import os
import subprocess
import tempfile
import textwrap
import unittest

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HACK, "build-fullsend.sh")
COMMIT = "d" * 40

FAKE_GIT = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "$GIT_LOG"
repo=
if [[ "${1:-}" == "-C" ]]; then
  repo=$2
  shift 2
fi
case "${1:-}" in
  ls-remote)
    if [[ "${FAKE_RESOLVE:-yes}" == yes ]]; then
      printf '%s\\trefs/tags/%s\\n' "$FAKE_COMMIT" "$FAKE_TAG"
      printf '%s\\trefs/tags/%s^{}\\n' "$FAKE_COMMIT" "$FAKE_TAG"
    fi
    ;;
  init) ;;
  fetch) mkdir -p "$repo/cmd" ;;
  rev-parse) printf '%s\\n' "$FAKE_COMMIT" ;;
  check-ref-format) ;;
  checkout) ;;
  update-ref) ;;
  *) echo "unexpected git: $*" >&2; exit 1 ;;
esac
"""

FAKE_GO = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "$GO_LOG"
: > "$3"
"""

# The script reads the manifest with Ruby; this host has none. The shim only
# answers the one field the no-flag path asks for.
FAKE_RUBY = """#!/usr/bin/env bash
set -euo pipefail
for path; do :; done
sed -n 's/^ *fullsend_ref: *//p' "$path"
"""


def manifest(ref):
    return f"version: 1\ngithub:\n    fullsend_ref: {ref}\n    repos: []\n"


class BuildRefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin)
        for name, text in (
            ("git", FAKE_GIT),
            ("go", FAKE_GO),
            ("ruby", FAKE_RUBY),
        ):
            path = os.path.join(self.bin, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(textwrap.dedent(text))
            os.chmod(path, 0o755)
        self.git_log = os.path.join(self.tmp.name, "git.log")
        self.go_log = os.path.join(self.tmp.name, "go.log")
        self.manifest = os.path.join(self.tmp.name, "repos.yaml")
        with open(self.manifest, "w", encoding="utf-8") as handle:
            handle.write(manifest("v0.57.1"))

    def build(self, *args, tag="v0.58.0", resolve="yes"):
        env = dict(
            os.environ,
            PATH=self.bin + os.pathsep + os.environ["PATH"],
            GIT_LOG=self.git_log,
            GO_LOG=self.go_log,
            FAKE_COMMIT=COMMIT,
            FAKE_TAG=tag,
            FAKE_RESOLVE=resolve,
        )
        destination = os.path.join(self.tmp.name, "out")
        return subprocess.run(
            ["bash", SCRIPT, *args, destination, self.manifest],
            env=env,
            capture_output=True,
            text=True,
        )

    def logged(self, path):
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def source_ref(self):
        path = os.path.join(self.tmp.name, "out", "fullsend-source-ref")
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()

    def test_ref_builds_that_tag_without_a_pin_file(self):
        out = self.build("--ref", "v0.58.0", tag="v0.58.0")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.source_ref(), "v0.58.0")
        revision = os.path.join(self.tmp.name, "out", "fullsend-source-revision")
        with open(revision, encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), COMMIT)
        self.assertIn("refs/tags/v0.58.0", self.logged(self.git_log))

    def test_without_cli_builds_only_the_validator(self):
        out = self.build("--ref", "v0.58.0", "--without-cli", tag="v0.58.0")
        self.assertEqual(out.returncode, 0, out.stderr)
        built = os.path.join(self.tmp.name, "out")
        self.assertFalse(os.path.exists(os.path.join(built, "fullsend")))
        self.assertTrue(
            os.path.exists(os.path.join(built, "validate-manifest"))
        )
        self.assertNotIn("./cmd/fullsend", self.logged(self.go_log))
        self.assertIn("./cmd/fleet-manifest-validate", self.logged(self.go_log))

    def test_no_ref_builds_the_manifests_own_ref(self):
        out = self.build()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.source_ref(), "v0.57.1")
        self.assertNotIn("ls-remote", self.logged(self.git_log))

    def test_an_invalid_ref_fails_before_anything_runs(self):
        out = self.build("--ref", "v0.58")
        self.assertEqual(out.returncode, 1)
        self.assertIn("not a release tag", out.stderr)
        self.assertEqual(self.logged(self.git_log), "")
        self.assertEqual(self.logged(self.go_log), "")

    def test_an_unresolvable_ref_fails_before_building(self):
        out = self.build("--ref", "v0.59.0", tag="v0.59.0", resolve="no")
        self.assertEqual(out.returncode, 1)
        self.assertIn("does not resolve", out.stderr)
        self.assertNotIn("fetch", self.logged(self.git_log))
        self.assertEqual(self.logged(self.go_log), "")


if __name__ == "__main__":
    unittest.main()
