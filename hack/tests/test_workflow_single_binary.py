"""Assert the pipeline produces exactly one toolchain, from the agreed ref.

This is the spec's one-ref property expressed as a text check over the
workflow: a second build step, or a toolchain fed by `matrix.manifest`, would
put two programs in one pipeline.
"""

import os
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "manifest-check.yml")


def steps():
    with open(WORKFLOW, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    return [
        (job_name, step)
        for job_name, job in doc["jobs"].items()
        for step in job.get("steps") or []
    ]


def toolchain_steps():
    return [
        (job_name, step["run"])
        for job_name, step in steps()
        if "fleet.py toolchain" in (step.get("run") or "")
    ]


def pin_steps():
    return [
        (index, step.get("run") or "", step.get("uses") or "")
        for index, (job, step) in enumerate(steps())
        if job == "pin"
    ]


class SingleBinaryTests(unittest.TestCase):
    def test_pipeline_produces_the_toolchain_once_from_the_agreed_ref(self):
        found = toolchain_steps()
        self.assertEqual(len(found), 1, found)
        job_name, run = found[0]
        self.assertEqual(job_name, "pin")

    def test_no_job_produces_a_toolchain_from_a_matrix_entry(self):
        for job_name, run in toolchain_steps():
            self.assertNotIn("matrix.manifest", run, job_name)

    def test_the_toolchain_manifest_is_the_first_in_sorted_order(self):
        _, run = toolchain_steps()[0]
        self.assertIn("sort", run)
        self.assertIn("manifests[0]", run)

    def test_no_job_builds_the_cli_behind_the_toolchain(self):
        for job_name, step in steps():
            self.assertNotIn("hack/build-fullsend.sh", step.get("run") or "")

    def test_cosign_is_installed_before_the_toolchain(self):
        uses = [uses for _, _, uses in pin_steps()]
        self.assertTrue(any(uses.startswith("sigstore/cosign-installer") for uses in uses))
        installed = next(
            index
            for index, _, uses in pin_steps()
            if uses.startswith("sigstore/cosign-installer")
        )
        produced = next(
            index
            for index, run, _ in pin_steps()
            if "fleet.py toolchain" in run
        )
        self.assertLess(installed, produced)

    def test_agreement_is_proved_before_anything_uses_a_release(self):
        agreement = next(
            index
            for index, run, _ in pin_steps()
            if "check_fleet_pin.py agreement" in run
        )
        produced = next(
            index
            for index, run, _ in pin_steps()
            if "fleet.py toolchain" in run
        )
        tests = next(
            index
            for index, run, _ in pin_steps()
            if "unittest discover" in run
        )
        self.assertLess(agreement, produced)
        self.assertLess(agreement, tests)

    def test_the_artifact_carries_only_the_two_programs(self):
        upload = next(
            step
            for job, step in steps()
            if job == "pin"
            and (step.get("uses") or "").startswith("actions/upload-artifact")
        )
        path = upload["with"]["path"]
        self.assertIn("steps.build.outputs.destination }}/fullsend", path)
        self.assertIn(
            "steps.build.outputs.destination }}/validate-manifest", path
        )
        self.assertNotIn("name: fullsend-bin\n          path: ${{", path)


if __name__ == "__main__":
    unittest.main()
