import json
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tke_jenkins_capacity as capacity


def load(path):
    return json.loads(subprocess.check_output(["yq", "eval", "-j", ".", path]))


def healthy(name):
    return {"metadata": {"name": name}, "spec": {},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


class CapacityTest(unittest.TestCase):
    def setUp(self):
        self.pod = healthy("reserve")
        self.node = healthy("landing")
        self.node["metadata"]["labels"] = {"compute-class": "ee-application", capacity.ZONE: "here"}
        self.claim = healthy("claim")
        self.claim["status"]["nodeName"] = "landing"
        self.claim["spec"]["expireAfter"] = "Never"

    def check(self):
        capacity.verify(self.pod, self.node, [self.claim], "here")

    def test_release_contract(self):
        pool = load("infrastructure/tencentcloud/node-pools/ee-application.yaml")
        self.assertEqual(pool["spec"]["template"]["spec"]["expireAfter"], "Never")
        for env in ("prod", "staging"):
            cfg = load(f"apps/tencentcloud/jenkins/release/{env}/values-controller.yaml")["controller"]
            self.assertEqual(cfg["nodeSelector"], {"compute-class": "ee-application"})
            self.assertTrue(cfg["podDisruptionBudget"]["enabled"])
            self.assertEqual(str(cfg["podDisruptionBudget"]["maxUnavailable"]), "0")

    def test_production_rollout_in_controller_values(self):
        root = Path("apps/tencentcloud/jenkins/release/prod")
        inline = load(root / "release.yaml")["spec"]["values"]["controller"]
        self.assertNotIn("updateStrategy", inline)
        self.assertNotIn("podAnnotations", inline)
        controller = load(root / "values-controller.yaml")["controller"]
        self.assertEqual(controller["updateStrategy"], {"type": "OnDelete"})
        annotations = controller["podAnnotations"]
        self.assertEqual(annotations["karpenter.sh/do-not-disrupt"], "true")
        self.assertNotIn("karpenter.sh/do-not-evict", annotations)

    def test_staging_rollout_overrides(self):
        release = load("apps/tencentcloud/jenkins/release/staging/release.yaml")
        controller = release["spec"]["values"]["controller"]
        self.assertEqual(controller["updateStrategy"], {"type": "OnDelete", "rollingUpdate": None})
        self.assertEqual(controller["podAnnotations"]["karpenter.sh/do-not-disrupt"], "true")
        self.assertIsNone(controller["podAnnotations"]["karpenter.sh/do-not-evict"])

    def test_production_needs_headroom_after_handoff(self):
        for name in ("jenkins-capacity", "jenkins-0"):
            self.pod["metadata"]["name"] = name
            self.node["status"]["allocatable"] = {"cpu": "11999m"}
            with self.assertRaisesRegex(SystemExit, "CPU"):
                self.check()
            self.node["status"]["allocatable"]["cpu"] = "16"
            self.check()

    def test_placement(self):
        self.check()
        for obj in (self.pod, self.node, self.claim):
            obj["metadata"]["deletionTimestamp"] = "now"
            with self.assertRaises(SystemExit):
                self.check()
            del obj["metadata"]["deletionTimestamp"]
        self.claim["spec"]["expireAfter"] = "168h"
        with self.assertRaises(SystemExit):
            self.check()

    def test_compute_class_is_independent_of_pool_name(self):
        labels = self.node["metadata"]["labels"]
        self.check()
        labels["karpenter.sh/nodepool"] = "another-application-pool"
        self.check()
        labels["karpenter.sh/nodepool"] = "ee-application"
        labels["compute-class"] = "ci-worker"
        with self.assertRaises(SystemExit):
            self.check()

    def test_require_one_ready_non_expiring_claim(self):
        for claims in ([], [self.claim, self.claim]):
            with self.assertRaisesRegex(SystemExit, "NodeClaim"):
                capacity.verify(self.pod, self.node, claims, "here")
        self.claim["status"]["conditions"][0]["status"] = "False"
        with self.assertRaisesRegex(SystemExit, "NodeClaim"):
            self.check()

    def test_reject_disruption_and_wrong_zone(self):
        self.node["spec"]["taints"] = [{"key": "karpenter.sh/disrupted", "effect": "NoSchedule"}]
        with self.assertRaises(SystemExit):
            self.check()
        self.node["spec"].clear()
        self.node["metadata"]["labels"][capacity.ZONE] = "elsewhere"
        with self.assertRaises(SystemExit):
            self.check()

    def test_pv_and_reservation(self):
        expr = {"key": capacity.ZONE, "operator": "In", "values": ["here"]}
        terms = [{"matchExpressions": [expr]}]
        pv = {"spec": {"nodeAffinity": {"required": {"nodeSelectorTerms": terms}}}}
        for name, cpu, mem in (("jenkins", "12", "22Gi"), ("jenkins-staging", "1", "4Gi")):
            spec = capacity.reserve(name, capacity.volume_zone(pv))["spec"]
            self.assertEqual(spec["nodeSelector"], {"compute-class": "ee-application", capacity.ZONE: "here"})
            self.assertNotIn("volumes", spec)
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertEqual(spec["containers"][0]["resources"]["requests"], {"cpu": cpu, "memory": mem})
        expr["values"].append("elsewhere")
        with self.assertRaises(SystemExit):
            capacity.volume_zone(pv)
