"""Offline rendered scheduling contract; run directly with python3 (requires kustomize and Ruby)."""

import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
POOL_KEY = "cloud.google.com/gke-nodepool"
SAFE_TO_EVICT = "cluster-autoscaler.kubernetes.io/safe-to-evict"
TOLERATION = {"key": "dedicated", "operator": "Equal", "value": "apps-public", "effect": "NoSchedule"}
JOBS = {
    "cost-insight-l4-qa-kernel-test",
    "cost-insight-l4-gcp-qa-dbaas-dev",
    "cost-insight-l4-gcp-qa-system-testing-dev",
    "cost-insight-l4-qa-infra-dev",
    "cost-insight-l4-pingcap-testing-account",
    "cost-insight-l4-aws-676546228356",
    "cost-insight-l4-aws-296171618728-sync",
    "cost-insight-l4-aws-131464424160",
    "cost-insight-l4-aws-986330900858",
    "cost-insight-l4-aws-f04",
    "cost-insight-l4-azure-dev",
    "cost-insight-azure-utilization-daily-publish",
    "cost-insight-azure-utilization-daily-drain",
    "cost-insight-tencent-machine-daily",
    "cost-insight-sync-aws-billing-summary",
    "cost-insight-sync-alibaba-billing-summary",
    "cost-insight-sync-tencent-billing-summary",
    "cost-insight-sync-aws-unmatched-resources",
}


class PublicSchedulingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = subprocess.check_output(["kustomize", "build", str(ROOT)])
        cls.objects = json.loads(subprocess.check_output(
            ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load_stream(STDIN.read))"],
            input=raw,
        ))
        cls.jobs = {row["metadata"]["name"]: row for row in cls.objects if row["kind"] == "CronJob"}

    def test_exactly_eighteen_approved_jobs_migrate(self):
        self.assertEqual(len(JOBS), 18)
        self.assertTrue(JOBS <= self.jobs.keys())
        for name in JOBS:
            with self.subTest(job=name):
                job = self.jobs[name]
                self.assertEqual(job["metadata"]["namespace"], "apps")
                self.assertIs(job["spec"]["suspend"], False)
                template = job["spec"]["jobTemplate"]["spec"]["template"]
                self.assertEqual(template["spec"]["nodeSelector"][POOL_KEY], "pool-apps-public")
                self.assertEqual(template["spec"]["tolerations"], [TOLERATION])
                self.assertEqual(template["metadata"]["annotations"][SAFE_TO_EVICT], "false")

    def test_excluded_jobs_and_manual_pods_do_not_migrate(self):
        # This live-paused job is deliberately excluded even though Git says suspend: false.
        self.assertIs(self.jobs["cost-insight-sync-gcp-unmatched-resources"]["spec"]["suspend"], False)
        for obj in self.objects:
            if obj["kind"] == "CronJob":
                if obj["metadata"]["name"] in JOBS:
                    continue
                template = obj["spec"]["jobTemplate"]["spec"]["template"]
            elif obj["kind"] == "Pod":
                template = obj
            else:
                continue
            with self.subTest(kind=obj["kind"], name=obj["metadata"]["name"]):
                self.assertNotIn(POOL_KEY, template["spec"].get("nodeSelector", {}))
                self.assertNotIn(TOLERATION, template["spec"].get("tolerations", []))
                self.assertNotIn(SAFE_TO_EVICT, template.get("metadata", {}).get("annotations", {}))

    def test_existing_architecture_and_compute_class_selectors_survive(self):
        for name in (
            "cost-insight-azure-utilization-daily-publish",
            "cost-insight-azure-utilization-daily-drain",
            "cost-insight-tencent-machine-daily",
            "cost-insight-sync-aws-billing-summary",
            "cost-insight-sync-tencent-billing-summary",
        ):
            with self.subTest(job=name):
                selector = self.jobs[name]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["nodeSelector"]
                self.assertEqual(selector["kubernetes.io/arch"], "amd64")
                if name in {"cost-insight-azure-utilization-daily-publish",
                            "cost-insight-azure-utilization-daily-drain", "cost-insight-tencent-machine-daily"}:
                    self.assertEqual(selector["cloud.google.com/compute-class"], "ee-application")


if __name__ == "__main__":
    unittest.main()
