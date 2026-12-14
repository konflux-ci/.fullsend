"""Assert the pipeline builds exactly one CLI, from the ref every manifest names.

This is the spec's single-binary property expressed as a text check over the
workflow: a second build step, or a build fed by `matrix.manifest`, would put
two programs in one pipeline.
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


def build_steps():
    return [
        (job_name, step["run"])
        for job_name, step in steps()
        if "hack/build-fullsend.sh" in (step.get("run") or "")
    ]


class SingleBinaryTests(unittest.TestCase):
    def test_pipeline_builds_the_cli_once_from_the_agreed_ref(self):
        found = build_steps()
        self.assertEqual(len(found), 1, found)
        job_name, run = found[0]
        self.assertEqual(job_name, "pin")
        self.assertIn("--ref", run)

    def test_no_job_builds_from_a_manifest(self):
        for job_name, run in build_steps():
            self.assertNotIn("matrix.manifest", run, job_name)

    def test_the_build_manifest_is_the_first_in_sorted_order(self):
        _, run = build_steps()[0]
        self.assertIn("sort", run)
        self.assertIn("manifests[0]", run)

    def test_agreement_is_proved_before_the_build(self):
        pin_steps = [
            step.get("run") or "" for job, step in steps() if job == "pin"
        ]
        agreement = next(
            index
            for index, run in enumerate(pin_steps)
            if "check_fleet_pin.py agreement" in run
        )
        build = next(
            index
            for index, run in enumerate(pin_steps)
            if "hack/build-fullsend.sh" in run
        )
        self.assertLess(agreement, build)


if __name__ == "__main__":
    unittest.main()
