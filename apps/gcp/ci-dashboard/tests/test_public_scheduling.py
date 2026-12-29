"""Offline regression checks: python3 apps/gcp/ci-dashboard/tests/test_public_scheduling.py."""

import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
POOL_KEY = "cloud.google.com/gke-nodepool"
TOLERATION = {"key": "dedicated", "operator": "Equal", "value": "apps-public", "effect": "NoSchedule"}
SAFE_TO_EVICT = "cluster-autoscaler.kubernetes.io/safe-to-evict"
JOBS = {
    "ci-dashboard-sync-builds",
    "ci-dashboard-sync-pr-events",
    "ci-dashboard-refresh-build-derived",
    "ci-dashboard-sync-flaky-issues",
    "ci-dashboard-archive-error-logs",
    "ci-dashboard-analyze-errors",
    "ci-dashboard-data-freshness-check",
}


def load(filename):
    output = subprocess.check_output(["yq", "-o=json", "-I=0", ".", str(ROOT / filename)], text=True)
    return [json.loads(line) for line in output.splitlines() if line.strip()]


class PublicSchedulingTest(unittest.TestCase):
    def check_scheduling(self, spec):
        self.assertEqual(spec.get("nodeSelector", {}).get(POOL_KEY), "pool-apps-public")
        self.assertIn(TOLERATION, spec.get("tolerations", []))

    def test_resident_pods(self):
        values = load("release.yaml")[0]["spec"]["values"]
        self.check_scheduling(values)
        self.assertEqual(values["nodeSelector"]["kubernetes.io/arch"], "amd64")
        self.assertNotIn(SAFE_TO_EVICT, values.get("podAnnotations", {}))
        for filename in ("jenkins-worker.yaml", "pod-watcher.yaml"):
            with self.subTest(filename=filename):
                template = load(filename)[0]["spec"]["template"]
                self.check_scheduling(template["spec"])
                self.assertNotIn(SAFE_TO_EVICT, template["metadata"].get("annotations", {}))

    def test_only_seven_enabled_jobs_migrate(self):
        jobs = load("cronjobs.yaml")
        self.assertEqual({j["metadata"]["name"] for j in jobs if not j["spec"]["suspend"]}, JOBS)
        for job in jobs:
            with self.subTest(job=job["metadata"]["name"]):
                template = job["spec"]["jobTemplate"]["spec"]["template"]
                if job["metadata"]["name"] in JOBS:
                    self.check_scheduling(template["spec"])
                    self.assertEqual(template["metadata"]["annotations"][SAFE_TO_EVICT], "false")
                else:
                    self.assertNotIn(POOL_KEY, template["spec"].get("nodeSelector", {}))
                    self.assertNotIn(TOLERATION, template["spec"].get("tolerations", []))
                    self.assertNotIn(SAFE_TO_EVICT, template["metadata"].get("annotations", {}))


if __name__ == "__main__":
    unittest.main()
