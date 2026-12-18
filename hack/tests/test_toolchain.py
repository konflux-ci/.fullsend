"""The one toolchain: a verified CLI and renderer from the same release.

The seam is `ensure(ref, manifest)`, which takes the command runner as a
parameter so every command it builds (the download, the cosign verification,
the checksum check, the renderer build) is asserted offline. `cache_key(ref)` is
the pure cache identity. Expected command lines come from the recipe
RedHatInsights/hcc-fullsend documents in
`.github/actions/install-fullsend-cli/action.yml`, not from this driver.
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HACK)

import fleet  # noqa: E402

REF = "v0.57.1"
COMMIT = "d" * 40
ISSUER = "https://token.actions.githubusercontent.com"
IDENTITY = (
    "https://github.com/fullsend-ai/fullsend/.github/workflows/"
    f"release.yml@refs/tags/{REF}"
)
MANIFEST = "manifests/konflux-ci/repos.yaml"


class Result:
    def __init__(self, code=0, out="", err=""):
        self.returncode = code
        self.stdout = out
        self.stderr = err


class Runner:
    """A command runner that writes what each command would produce.

    `fail` names one step; when that step runs it returns a failure and
    nothing after it is written.
    """

    def __init__(
        self,
        fail=None,
        detail="failed",
        fail_at=None,
        checksums=None,
        checkout_revision=None,
    ):
        self.calls = []
        self.fail = fail
        self.fail_at = fail_at
        self.detail = detail
        self.checksums = checksums
        self.checkout_revision = checkout_revision or COMMIT
        self.staging = None
        self.source = None

    def _output(self, command):
        if "-o" in command:
            return command[command.index("-o") + 1]
        return None

    def _result(self, step, command, **kwargs):
        if self.fail == step:
            return Result(1, "", self.detail)
        if command[0] == "curl":
            destination = command[command.index("-o") + 1]
            url = command[-1]
            ref = url.rsplit("/", 2)[-2]
            archive = fleet.release_assets(ref)[0]
            if destination.endswith("checksums.txt"):
                body = self.checksums
                if body is None:
                    body = f"{'a' * 64}  {archive}\n"
            else:
                body = "release asset\n"
            with open(destination, "w", encoding="utf-8") as handle:
                handle.write(body)
        elif command[0] == "cosign":
            pass
        elif command[0] == "sha256sum":
            pass
        elif command[0] == "tar":
            staging = command[command.index("-C") + 1]
            path = os.path.join(staging, "fullsend")
            with open(path, "w") as handle:
                handle.write("cli\n")
            os.chmod(path, 0o755)
        elif command[0].endswith("build-fullsend.sh"):
            self.staging = command[-2]
            self.source = command[command.index("--source-checkout") + 1]
            os.makedirs(os.path.join(self.source, "cmd"), exist_ok=True)
            validator = os.path.join(self.staging, "validate-manifest")
            with open(validator, "w") as handle:
                handle.write("validator\n")
            os.chmod(validator, 0o755)
            with open(
                os.path.join(self.staging, "fullsend-source-ref"), "w"
            ) as handle:
                handle.write(REF + "\n")
            with open(
                os.path.join(self.staging, "fullsend-source-revision"), "w"
            ) as handle:
                handle.write(self.checkout_revision + "\n")
        elif command[0] == "go":
            path = self._output(command)
            with open(path, "w") as handle:
                handle.write("binary\n")
            os.chmod(path, 0o755)
        elif command[0] == "git" and "ls-remote" in command:
            tag = next(
                (
                    arg[len("refs/tags/"):].removesuffix("^{}")
                    for arg in command
                    if arg.startswith("refs/tags/")
                ),
                REF,
            )
            return Result(
                0,
                f"{COMMIT}\trefs/tags/{tag}\n"
                f"{COMMIT}\trefs/tags/{tag}^{{}}\n",
            )
        elif command[0] == "git" and "rev-parse" in command:
            return Result(0, self.checkout_revision + "\n")
        return Result()

    def __call__(self, command, **kwargs):
        self.calls.append((list(command), dict(kwargs)))
        if self.fail_at == len(self.calls):
            return Result(1, "", self.detail)
        step = command[0]
        if command[0].endswith("build-fullsend.sh"):
            step = "build-fullsend.sh"
        if command[0] == "go":
            step = "go build"
        return self._result(step, command, **kwargs)

    def named(self, part):
        return [command for command, _ in self.calls if part in " ".join(command)]

    def first(self, name):
        return next(command for command, _ in self.calls if command[0] == name)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (
            fleet.BUILD_ROOT,
            fleet.HACK,
            fleet.find_tool,
            os.environ.get("FULLSEND_SRC"),
            os.environ.get("GITHUB_ENV"),
            os.environ.get("GITHUB_OUTPUT"),
        )
        self.addCleanup(self.restore)
        fleet.BUILD_ROOT = os.path.join(self.tmp.name, "cache")
        self.hack = os.path.join(self.tmp.name, "hack")
        os.makedirs(os.path.join(self.hack, "manifest-validator"))
        os.makedirs(os.path.join(self.hack, "config-renderer"))
        os.makedirs(os.path.join(self.hack, "release-facts"))
        os.makedirs(os.path.join(self.hack, "fleetmanifest"))
        for path, text in (
            ("build-fullsend.sh", "#!/bin/sh\n"),
            ("manifest-validator/main.go", "package main\n"),
            ("config-renderer/main.go", "package main\n"),
            ("release-facts/main.go", "package main\n"),
            ("fleetmanifest/manifest.go", "package fleetmanifest\n"),
        ):
            with open(os.path.join(self.hack, path), "w") as handle:
                handle.write(text)
        fleet.HACK = self.hack
        fleet.find_tool = lambda name: f"/usr/bin/{name}"
        linux = mock.patch.object(
            fleet.platform, "system", return_value="Linux"
        )
        linux.start()
        self.addCleanup(linux.stop)
        os.environ.pop("GITHUB_ENV", None)
        os.environ.pop("GITHUB_OUTPUT", None)

    def restore(self):
        build_root, hack, find_tool, fullsend_src, github_env, github_output = (
            self.saved
        )
        fleet.BUILD_ROOT = build_root
        fleet.HACK = hack
        fleet.find_tool = find_tool
        for name, value in (
            ("FULLSEND_SRC", fullsend_src),
            ("GITHUB_ENV", github_env),
            ("GITHUB_OUTPUT", github_output),
        ):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def destination(self, ref=REF):
        return os.path.join(fleet.BUILD_ROOT, fleet.cache_key(ref))


class CacheKeyTests(Fixture):
    def test_the_key_names_the_ref(self):
        self.assertNotEqual(fleet.cache_key(REF), fleet.cache_key("v0.58.0"))

    def test_the_key_names_the_architecture(self):
        with mock.patch.object(fleet, "architecture", return_value="amd64"):
            amd64 = fleet.cache_key(REF)
        with mock.patch.object(fleet, "architecture", return_value="arm64"):
            self.assertNotEqual(amd64, fleet.cache_key(REF))

    def test_the_release_asset_names_the_architecture(self):
        with mock.patch.object(fleet.platform, "machine", return_value="x86_64"):
            self.assertEqual(fleet.architecture(), "amd64")
            self.assertEqual(
                fleet.release_assets(REF)[0],
                "fullsend_0.57.1_linux_amd64.tar.gz",
            )
        with mock.patch.object(fleet.platform, "machine", return_value="aarch64"):
            self.assertEqual(fleet.architecture(), "arm64")
            self.assertEqual(
                fleet.release_assets(REF)[0],
                "fullsend_0.57.1_linux_arm64.tar.gz",
            )

    def test_the_key_tracks_the_renderer_and_loader_sources(self):
        before = fleet.cache_key(REF)
        with open(os.path.join(self.hack, "config-renderer", "main.go"), "w") as handle:
            handle.write("package main\n// changed\n")
        self.assertNotEqual(before, fleet.cache_key(REF))
        renderer = fleet.cache_key(REF)
        with open(os.path.join(self.hack, "fleetmanifest", "manifest.go"), "w") as fh:
            fh.write("package fleetmanifest\n// changed\n")
        self.assertNotEqual(renderer, fleet.cache_key(REF))

    def test_the_key_tracks_the_validator_and_build_script(self):
        seen = {fleet.cache_key(REF)}
        for path in ("manifest-validator/main.go", "build-fullsend.sh"):
            with open(os.path.join(self.hack, path), "w") as handle:
                handle.write("changed\n")
            seen.add(fleet.cache_key(REF))
        self.assertEqual(len(seen), 3)

    def test_python_cache_files_do_not_move_the_key(self):
        before = fleet.cache_key(REF)
        path = os.path.join(self.hack, "config-renderer", "__pycache__")
        os.makedirs(path)
        with open(os.path.join(path, "main.cpython-312.pyc"), "w") as handle:
            handle.write("generated\n")
        self.assertEqual(before, fleet.cache_key(REF))


class EnsureTests(Fixture):
    def ensure(self, runner, ref=REF):
        return fleet.ensure(ref, MANIFEST, run=runner, out=lambda *a: None)

    def test_the_exact_download_and_verification_recipe_runs(self):
        runner = Runner()
        build = self.ensure(runner)
        staging = runner.staging
        urls = [
            " ".join(command)
            for command in runner.named("curl")
        ]
        for asset in (
            f"fullsend_0.57.1_linux_{fleet.architecture()}.tar.gz",
            "checksums.txt",
            "checksums.txt.sigstore.json",
        ):
            self.assertTrue(
                any(
                    f"https://github.com/fullsend-ai/fullsend/releases/download/"
                    f"{REF}/{asset}" in line
                    for line in urls
                ),
                asset,
            )
        cosign = runner.first("cosign")
        self.assertEqual(cosign[0:2], ["cosign", "verify-blob"])
        self.assertTrue(cosign[2].endswith("checksums.txt"))
        self.assertEqual(
            cosign[3:],
            [
                "--bundle",
                os.path.join(staging, "checksums.txt.sigstore.json"),
                "--certificate-oidc-issuer",
                ISSUER,
                "--certificate-identity",
                IDENTITY,
                "--certificate-github-workflow-sha",
                COMMIT,
            ],
        )
        checksum, kwargs = next(
            call for call in runner.calls if call[0][0] == "sha256sum"
        )
        self.assertEqual(
            checksum,
            ["sha256sum", "-c", fleet.release_assets(REF)[0] + ".sha256"],
        )
        self.assertEqual(kwargs.get("cwd"), staging)
        tar = runner.first("tar")
        self.assertEqual(tar[0:2], ["tar", "-xzf"])
        self.assertTrue(tar[2].endswith(fleet.release_assets(REF)[0]))
        self.assertEqual(tar[3:], ["-C", staging, "fullsend"])
        order = [command[0] for command, _ in runner.calls]
        self.assertLess(order.index("cosign"), order.index("sha256sum"))
        self.assertLess(order.index("sha256sum"), order.index("tar"))

    def test_a_cached_renderer_that_lost_its_execute_bit_is_rebuilt(self):
        build = self.ensure(Runner())
        os.chmod(build.renderer, 0o644)
        second = Runner()
        again = self.ensure(second)
        self.assertTrue(second.calls)
        self.assertTrue(os.access(again.renderer, os.X_OK))

    def test_two_publishers_build_one_toolchain(self):
        import threading
        import time

        barrier = threading.Barrier(2)
        runners = [Runner(), Runner()]
        results = []

        def publish(index):
            runner = runners[index]
            original = runner.__call__

            def slow(command, **kwargs):
                time.sleep(0.005)
                return original(command, **kwargs)

            barrier.wait()
            results.append(
                fleet.ensure(REF, MANIFEST, run=slow, out=lambda *a: None)
            )

        threads = [
            threading.Thread(target=publish, args=(index,)) for index in (0, 1)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        built = [runner for runner in runners if runner.calls]
        self.assertEqual(len(built), 1)
        self.assertEqual(results[0].destination, results[1].destination)
        for build in results:
            self.assertTrue(os.access(build.renderer, os.X_OK))

    def test_the_cli_is_downloaded_rather_than_built_from_source(self):
        runner = Runner()
        self.ensure(runner)
        self.assertFalse(runner.named("./cmd/fullsend"))
        script = runner.named("build-fullsend.sh")[0]
        self.assertEqual(
            script[1:5],
            ["--ref", REF, "--without-cli", "--source-checkout"],
        )
        self.assertEqual(script[-1], MANIFEST)

    def test_the_renderer_builds_in_the_same_checkout_and_cache(self):
        runner = Runner()
        build = self.ensure(runner)
        go = runner.named("./cmd/config-renderer")[0]
        self.assertEqual(go[0:3], ["go", "build", "-o"])
        self.assertEqual(go[3], os.path.join(runner.staging, "config-renderer"))
        cwd = next(
            kwargs["cwd"] for command, kwargs in runner.calls if command == go
        )
        self.assertEqual(cwd, runner.source)
        self.assertEqual(
            build.renderer, os.path.join(build.destination, "config-renderer")
        )
        self.assertTrue(os.path.exists(build.renderer))

    def test_the_returned_paths_are_the_cached_toolchain(self):
        build = self.ensure(Runner())
        self.assertEqual(build.destination, self.destination())
        self.assertEqual(build.fullsend, os.path.join(build.destination, "fullsend"))
        self.assertEqual(
            build.validator, os.path.join(build.destination, "validate-manifest")
        )
        self.assertEqual(
            build.renderer, os.path.join(build.destination, "config-renderer")
        )
        self.assertEqual(build.revision, COMMIT)
        with open(
            os.path.join(build.destination, "fullsend-source-revision")
        ) as handle:
            self.assertEqual(handle.read().strip(), COMMIT)
        with open(
            os.path.join(build.destination, "config-renderer-source-revision")
        ) as handle:
            self.assertEqual(handle.read().strip(), COMMIT)
        with open(os.path.join(build.destination, "fullsend-source-ref")) as handle:
            self.assertEqual(handle.read().strip(), REF)

    def test_a_complete_cache_entry_is_reused(self):
        self.ensure(Runner())
        second = Runner()
        build = self.ensure(second)
        self.assertEqual(second.calls, [])
        self.assertEqual(build.revision, COMMIT)

    def test_a_complete_entry_for_another_ref_is_not_reused(self):
        self.ensure(Runner())
        runner = Runner()
        build = self.ensure(runner, ref="v0.58.0")
        self.assertTrue(runner.calls)
        self.assertNotEqual(build.destination, self.destination())

    def test_the_checkout_is_exported(self):
        build = self.ensure(Runner())
        self.assertEqual(os.environ.get("FULLSEND_SRC"), build.source)


class FailClosedTests(Fixture):
    def assert_fails(self, runner, error):
        with self.assertRaises(error) as caught:
            fleet.ensure(REF, MANIFEST, run=runner, out=lambda *a: None)
        self.assertFalse(os.path.exists(self.destination()))
        self.assertEqual(
            [name for name in os.listdir(fleet.BUILD_ROOT) if not name.endswith(".lock")],
            [],
        )
        return str(caught.exception)

    def test_a_checkout_for_another_commit_is_refused(self):
        runner = Runner(checkout_revision="e" * 40)
        message = self.assert_fails(runner, fleet.ToolchainError)
        self.assertIn("resolved to", message)

    def test_a_ref_that_is_not_a_release_tag_is_refused_first(self):
        for bad in ("../evil", "v1", "main", 1):
            runner = Runner()
            with self.subTest(ref=bad):
                with self.assertRaises(fleet.ToolchainError):
                    fleet.ensure(bad, MANIFEST, run=runner, out=lambda *a: None)
                self.assertEqual(runner.calls, [])
                self.assertFalse(os.path.exists(fleet.BUILD_ROOT))

    def test_a_non_linux_host_is_refused_first(self):
        with mock.patch.object(fleet.platform, "system", return_value="Darwin"):
            runner = Runner()
            with self.assertRaises(fleet.ToolchainError) as caught:
                fleet.ensure(
                    REF, MANIFEST, run=runner, out=lambda *a: None
                )
        self.assertIn("Linux", str(caught.exception))
        self.assertEqual(runner.calls, [])

    def test_a_missing_cosign_is_named_before_anything_downloads(self):
        fleet.find_tool = lambda name: None if name == "cosign" else f"/bin/{name}"
        runner = Runner()
        with mock.patch.dict(fleet.os.environ, {"COSIGN": ""}):
            message = self.assert_fails(runner, fleet.ToolMissing)
        self.assertIn("cosign", message)
        self.assertEqual(runner.calls, [])

    def test_cosign_can_come_from_the_environment(self):
        fleet.find_tool = lambda name: None if name == "cosign" else f"/bin/{name}"
        with tempfile.NamedTemporaryFile() as binary:
            os.chmod(binary.name, 0o700)
            with mock.patch.dict(fleet.os.environ, {"COSIGN": binary.name}):
                fleet.require_tools()
                self.assertEqual(fleet.cosign_program(), binary.name)

    def test_an_unusable_cosign_override_is_named(self):
        with mock.patch.dict(fleet.os.environ, {"COSIGN": "/nope/cosign"}):
            with self.assertRaises(fleet.ToolMissing) as caught:
                fleet.require_tools()
        self.assertIn("COSIGN=/nope/cosign", str(caught.exception))

    def test_a_missing_go_is_named(self):
        fleet.find_tool = lambda name: None if name == "go" else f"/bin/{name}"
        message = self.assert_fails(Runner(), fleet.ToolMissing)
        self.assertIn("go", message)

    def test_a_missing_release_asset_is_named(self):
        runner = Runner(
            fail="curl",
            detail="curl: (22) The requested URL returned error: 404",
        )
        message = self.assert_fails(runner, fleet.AssetMissing)
        self.assertIn("missing", message)

    def test_a_network_failure_is_named(self):
        runner = Runner(
            fail="curl", detail="curl: (6) Could not resolve host: github.com"
        )
        message = self.assert_fails(runner, fleet.NetworkFailure)
        self.assertIn("network", message)

    def test_a_bad_signature_is_named(self):
        runner = Runner(
            fail="cosign",
            detail=(
                "Error: verifying signature: cryptographic signature "
                "verification failed"
            ),
        )
        message = self.assert_fails(runner, fleet.SignatureInvalid)
        self.assertIn("signature", message)

    def test_a_workflow_sha_that_is_not_the_checkout_is_a_identity_error(self):
        runner = Runner(
            fail="cosign",
            detail=(
                "Error: failed to verify certificate identity: no matching "
                "CertificateIdentity found, last error: expected "
                "GithubWorkflowSHA to be \"0\"*40, got \"d\"*40"
            ),
        )
        message = self.assert_fails(runner, fleet.CertificateIdentityMismatch)
        self.assertIn("identity", message)

    def test_a_network_failure_during_verification_is_named(self):
        runner = Runner(
            fail="cosign",
            detail=(
                "Error: unable to fetch Rekor entry: dial tcp: lookup "
                "rekor.sigstore.dev: no such host"
            ),
        )
        message = self.assert_fails(runner, fleet.NetworkFailure)
        self.assertIn("network", message)

    def test_a_foreign_certificate_identity_is_named(self):
        runner = Runner(
            fail="cosign",
            detail=(
                "Error: none of the expected identities matched what was in "
                "the certificate"
            ),
        )
        message = self.assert_fails(runner, fleet.CertificateIdentityMismatch)
        self.assertIn("identity", message)

    def test_a_checksums_file_without_the_archive_is_a_mismatch(self):
        runner = Runner(checksums="deadbeef  other.tar.gz\n")
        message = self.assert_fails(runner, fleet.ChecksumMismatch)
        self.assertIn("checksums", message)
        self.assertEqual(runner.named("sha256sum"), [])

    def test_a_checksum_mismatch_is_named(self):
        runner = Runner(
            fail="sha256sum",
            detail="fullsend_0.57.1_linux_amd64.tar.gz: FAILED",
        )
        message = self.assert_fails(runner, fleet.ChecksumMismatch)
        self.assertIn("checksum", message)

    def test_a_renderer_build_failure_is_named(self):
        runner = Runner(
            fail="go build", detail="./cmd/config-renderer: build failed"
        )
        message = self.assert_fails(runner, fleet.RendererBuildFailed)
        self.assertIn("config-renderer", message)

    def test_a_failed_checkout_is_named(self):
        runner = Runner(fail="build-fullsend.sh", detail="could not fetch")
        message = self.assert_fails(runner, fleet.ToolchainError)
        self.assertIn("could not fetch", message)

    def test_every_failing_step_publishes_nothing(self):
        runner = Runner()
        fleet.ensure(REF, MANIFEST, run=runner, out=lambda *a: None)
        total = len(runner.calls)
        shutil.rmtree(self.destination())
        for index in range(1, total + 1):
            fault = Runner(fail_at=index, detail=f"step {index} failed")
            with self.subTest(step=index):
                with self.assertRaises(fleet.ToolchainError):
                    fleet.ensure(REF, MANIFEST, run=fault, out=lambda *a: None)
                self.assertFalse(os.path.exists(self.destination()))
                self.assertEqual(
                    [
                        name
                        for name in os.listdir(fleet.BUILD_ROOT)
                        if not name.endswith(".lock")
                    ],
                    [],
                )

    def test_a_failure_leaves_an_incomplete_entry_untouched(self):
        destination = self.destination()
        os.makedirs(fleet.BUILD_ROOT, mode=0o700, exist_ok=True)
        os.makedirs(destination, mode=0o700)
        marker = os.path.join(destination, "keep-me")
        with open(marker, "w") as handle:
            handle.write("incomplete\n")
        with self.assertRaises(fleet.RendererBuildFailed):
            fleet.ensure(
                REF, MANIFEST, run=Runner(fail="go build"), out=lambda *a: None
            )
        self.assertEqual(os.listdir(destination), ["keep-me"])


if __name__ == "__main__":
    unittest.main()
