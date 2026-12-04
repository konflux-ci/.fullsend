"""Assert the pipeline builds exactly one CLI, and builds it from the pin.

This is the spec's single-binary property expressed as a text check over the
workflow: a second build step, or a build fed by `matrix.manifest`, would put
two programs in one pipeline.
"""

import os
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "manifest-check.yml")


def build_steps():
    with open(WORKFLOW, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    steps = []
    for job_name, job in doc["jobs"].items():
        for step in job.get("steps") or []:
            run = step.get("run")
            if run and "hack/build-fullsend.sh" in run:
                steps.append((job_name, run))
    return steps


class SingleBinaryTests(unittest.TestCase):
    def test_pipeline_builds_the_cli_once_from_the_pin(self):
        steps = build_steps()
        self.assertEqual(len(steps), 1, steps)
        job_name, run = steps[0]
        self.assertEqual(job_name, "pin")
        self.assertIn("--pin", run)
        self.assertIn("fullsend.pin", run)

    def test_no_job_builds_from_a_manifest(self):
        for job_name, run in build_steps():
            self.assertNotIn("matrix.manifest", run, job_name)


if __name__ == "__main__":
    unittest.main()
