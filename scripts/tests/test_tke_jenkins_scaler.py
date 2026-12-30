import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path("apps/tencentcloud/jenkins/release/cpu-scaler")
sys.path.insert(0, str(ROOT / "base"))
import scaler


STAGE = "jenkins-staging"
PROD = "jenkins"


def fixture():
    name = STAGE + "-0"
    resources = {"requests": {"cpu": "1", "memory": "4Gi"},
                 "limits": {"cpu": "2", "memory": "4Gi"}}
    pod = {
        "metadata": {"name": name, "uid": "uid", "resourceVersion": "123", "ownerReferences": [
            {"kind": "StatefulSet", "controller": True, "name": STAGE}
        ]},
        "spec": {"containers": [{"name": "config-reload"}, {"name": "jenkins", "resources": resources}]},
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [{"name": "jenkins", "ready": True, "resources": resources,
                                   "restartCount": 1,
                                   "state": {"running": {"startedAt": "2026-01-01T00:00:00Z"}}}],
        },
    }
    metrics = {"metadata": {"name": name}, "timestamp": "2026-01-01T01:00:00Z", "window": "30s",
               "containers": [{"name": "config-reload", "usage": {"cpu": "9"}},
                              {"name": "jenkins", "usage": {"cpu": "1700m"}}]}
    return pod, metrics


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.key = ("uid", 0, scaler.STARTUP[PROD])
        self.w = scaler.Window()

    def sample(self, ts, usage, quiet=True):
        return self.w.decide(PROD, self.key, ts, usage, lambda: quiet)

    def test_fast_up_and_bounds(self):
        for ts in [0, 30, 60, 60, 90]:
            self.assertIsNone(self.sample(ts, 7900, False))
        self.assertEqual(self.sample(120, 7900, False), (6000, 12000))
        self.key = ("uid", 0, (8000, 14000))
        for ts in range(150, 400, 30):
            self.assertIsNone(self.sample(ts, 14000))

    def test_slow_down_and_busy_reset(self):
        for ts in range(0, 1800, 30):
            self.assertIsNone(self.sample(ts, 800))
        self.assertIsNone(self.sample(1800, 800, False))
        for ts in range(1830, 3630, 30):
            self.assertIsNone(self.sample(ts, 800))
        self.assertEqual(self.sample(3630, 800), (2000, 8000))
        self.key = ("uid", 0, (2000, 8000))
        for ts in range(3660, 6000, 30):
            self.assertIsNone(self.sample(ts, 0))

    def test_missing_data_restarts_and_replacements_break_continuity(self):
        for ts in (0, 60, 180, 240):
            self.assertIsNone(self.sample(ts, 8000))
        for ts, uid, restarts in ((300, "uid", 1), (360, "uid", 1), (420, "new", 1)):
            self.key = (uid, restarts, self.key[-1])
            self.assertIsNone(self.sample(ts, 8000))

    def test_no_false_scale_on_transient_pressure(self):
        for ts in range(0, 3000, 30):
            self.assertIsNone(self.sample(ts, 7000 if ts % 60 else 3100))

    def test_quantity_units(self):
        for value in ("1.5", "1500m", "1500000u", "1500000000n"):
            self.assertEqual(scaler.cpu(value), 1500)
        for value in ("-1", "NaN", "", "4Gi"):
            with self.assertRaises(ValueError):
                scaler.cpu(value)


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.p, self.m = fixture()
        self.now = scaler.stamp(self.m["timestamp"])

    def inspect(self):
        return scaler.inspect(STAGE, self.p, self.m, self.now)

    def test_sidecar_and_optimistic_concurrency(self):
        index, key, _, usage = self.inspect()
        self.assertEqual((index, key, usage), (1, ("uid", 1, (1000, 2000)), 1700))
        ops = scaler.patch(self.p, index, (500, 1500))
        self.assertEqual([o["value"] for o in ops if o["op"] == "test"], ["uid", "123", "jenkins"])
        self.assertEqual([(o["path"], o["value"]) for o in ops if o["op"] != "test"], [
            ("/spec/containers/1/resources/requests/cpu", "500m"),
            ("/spec/containers/1/resources/limits/cpu", "1500m"),
        ])

    def test_unready_pending_and_stale(self):
        for condition in ("PodResizePending", "PodResizeInProgress"):
            self.p["status"]["conditions"].append({"type": condition, "status": "True"})
            with self.assertRaises(ValueError):
                self.inspect()
            self.p["status"]["conditions"].pop()
        self.now += 91
        with self.assertRaises(ValueError):
            self.inspect()
        self.now -= 91
        self.p["status"]["conditions"].clear()
        with self.assertRaises(ValueError):
            self.inspect()

    def test_wrong_owner_deletion_and_restart_policy(self):
        for path, key, value in [
            (self.p["metadata"], "ownerReferences", []),
            (self.p["metadata"], "deletionTimestamp", "now"),
            (self.p["spec"]["containers"][1], "resizePolicy",
             [{"resourceName": "cpu", "restartPolicy": "RestartContainer"}]),
            (self.m, "window", "0s"),
            (self.m["metadata"], "name", "jenkins-0"),
            (self.p["status"]["containerStatuses"][0], "resources",
             {"limits": {"cpu": "2"}, "requests": {"cpu": "500m"}}),
        ]:
            with patch.dict(path, {key: value}), self.assertRaises(ValueError):
                self.inspect()

    def test_mode_and_exact_resize_path(self):
        for active in (False, True):
            w = scaler.Window()
            with patch.object(scaler, "api") as api:
                api.side_effect = [self.p, self.m] * 3 + [{}]
                for minute in range(3):
                    self.m["timestamp"] = f"2026-01-01T01:0{minute}:00Z"
                    with patch("scaler.time.time", return_value=self.now + 60 * minute):
                        scaler.tick(STAGE, w, active)
                self.assertEqual(api.call_count, 7 if active else 6)
                if active:
                    self.assertEqual(api.call_args.args[0], "/api/v1/namespaces/jenkins/pods/jenkins-staging-0/resize")


def build(path):
    data = subprocess.check_output(["kustomize", "build", str(path)])
    return [json.loads(subprocess.check_output(["yq", "eval", "-j", ".", "-"], input=doc))
            for doc in data.split(b"\n---\n") if doc.strip()]


class ManifestTest(unittest.TestCase):
    def test_permissions_and_modes(self):
        for env, target in (("staging", STAGE), ("prod", PROD)):
            for active in (False, True):
                objs = build(ROOT / (env + ("-active" if active else "")))
                by_kind = {o["kind"]: o for o in objs}
                self.assertEqual(len(objs), 5)
                name = target + "-cpu-scaler"
                self.assertTrue(all(o["metadata"]["namespace"] == "jenkins" for o in objs))
                rb = by_kind["RoleBinding"]
                self.assertEqual(rb["roleRef"]["name"], name)
                self.assertEqual(rb["subjects"], [{"kind": "ServiceAccount", "name": name, "namespace": "jenkins"}])
                rules = by_kind["Role"]["rules"]
                expected = [("", "pods", "get"), ("metrics.k8s.io", "pods", "get")]
                if active:
                    expected.append(("", "pods/resize", "patch"))
                self.assertEqual(rules, [
                    {"apiGroups": [group], "resources": [resource], "resourceNames": [target + "-0"],
                     "verbs": [verb]} for group, resource, verb in expected
                ])
                deployment = by_kind["Deployment"]["spec"]
                self.assertEqual(deployment["replicas"], 1)
                self.assertEqual(deployment["strategy"]["type"], "Recreate")
                pod = deployment["template"]["spec"]
                self.assertEqual(pod["serviceAccountName"], name)
                self.assertEqual(pod["containers"][0]["args"], [target] + (["--apply"] if active else []))
                self.assertEqual(pod["volumes"][0]["configMap"]["name"], by_kind["ConfigMap"]["metadata"]["name"])

    def test_only_staging_observer_in_flux(self):
        objs = build(ROOT.parent)
        scaler_objs = [o for o in objs if "cpu-scaler" in o["metadata"]["name"]]
        self.assertEqual(len(scaler_objs), 5)
        self.assertTrue(all(o["metadata"]["name"].startswith(STAGE + "-cpu-scaler") for o in scaler_objs))
        role, = [o for o in scaler_objs if o["kind"] == "Role"]
        self.assertTrue(all(r["verbs"] == ["get"] for r in role["rules"]))
