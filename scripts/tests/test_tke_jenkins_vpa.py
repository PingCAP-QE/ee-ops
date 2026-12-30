"""Check the Flux entry points, rendered Jenkins VPA policies and RBAC."""
import hashlib
import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path("apps/tencentcloud/jenkins")
NAME = "jenkins-staging-vpa"
PINS = {
    "recommender": "edf874b830984d1df9d60f839874eba42de3465051922b929754edc42ea0f69b",
    "updater": "b4a03d56131cc6f6c44cd91982b6db5961496f18b9bc24abe1c4b6160aefe04a",
}


def render(path):
    data = subprocess.check_output(["kustomize", "build", path])
    docs = subprocess.check_output(["yq", "eval-all", "-j", "[.]", "-"], input=data)
    return {(o["kind"], o["metadata"]["name"]): o for o in json.loads(docs)}


class StagingVPATest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.flux = render(ROOT)["Kustomization", NAME]["spec"]
        cls.resources = render(cls.flux["path"])

    def test_flux_isolation_and_crds(self):
        self.assertEqual(self.flux["path"], "./apps/tencentcloud/jenkins/staging-vpa")
        self.assertEqual(self.flux["dependsOn"], [{"name": "jenkins-release"}])
        self.assertTrue(self.flux["prune"])
        crds = set()
        for (kind, name), obj in self.resources.items():
            if kind == "CustomResourceDefinition":
                crds.add(name)
                self.assertEqual(obj["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"], "disabled")
                continue
            self.assertEqual(obj["metadata"]["namespace"], "jenkins")
            self.assertIn(kind, {"VerticalPodAutoscaler", "ServiceAccount", "Role", "RoleBinding",
                                 "Deployment", "ExternalSecret"})
            self.assertTrue(name == NAME or name.startswith(NAME + "-"))
        self.assertEqual(crds, {"verticalpodautoscalers.autoscaling.k8s.io",
                                "verticalpodautoscalercheckpoints.autoscaling.k8s.io"})
        raw = (ROOT / "staging-vpa/vpa-v1-crd-gen.yaml").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "2916e9b8e0699375ed8eca8af81e00c5a8cf9d68a70b4796e24d43794838d623")

    def test_singleton_cpu_only(self):
        self.assertEqual([n for k, n in self.resources if k == "VerticalPodAutoscaler"], [NAME])
        spec = self.resources["VerticalPodAutoscaler", NAME]["spec"]
        self.assertEqual(spec["targetRef"], {"kind": "StatefulSet", "apiVersion": "apps/v1",
                                             "name": "jenkins-staging"})
        self.assertEqual(spec["updatePolicy"], {"updateMode": "InPlace", "minReplicas": 1})
        self.assertEqual(spec["recommenders"], [{"name": NAME}])
        self.assertEqual(spec["resourcePolicy"]["containerPolicies"], [
            {"containerName": "jenkins", "mode": "Auto", "controlledResources": ["cpu"],
             "controlledValues": "RequestsAndLimits", "minAllowed": {"cpu": "500m"},
             "maxAllowed": {"cpu": "1"}},
            {"containerName": "*", "mode": "Off"},
        ])

    def test_pull_secret_only_projects_zot(self):
        spec = self.resources["ExternalSecret", NAME + "-pull"]["spec"]
        self.assertEqual(spec["data"], [{"secretKey": "data", "remoteRef": {
            "key": "ci_registry_auth_dockerconfig_json"}}])
        template = spec["target"]["template"]
        self.assertEqual(template["type"], "kubernetes.io/dockerconfigjson")
        self.assertEqual(template["data"], {".dockerconfigjson":
            '{{- $cfg := .data | fromJson -}} {{ dict "auths" (pick $cfg.auths "cr.pingcap.net") | toJson }}'})

    def test_pinned_mirrors_and_flags(self):
        secret = self.resources["ExternalSecret", NAME + "-pull"]["spec"]["target"]
        for part, digest in PINS.items():
            name = NAME + "-" + part
            deployment = self.resources["Deployment", name]["spec"]
            self.assertEqual(deployment["replicas"], 1)
            self.assertEqual(deployment["strategy"]["type"], "Recreate")
            pod = deployment["template"]["spec"]
            self.assertEqual(pod["serviceAccountName"], name)
            self.assertEqual(pod["imagePullSecrets"], [{"name": secret["name"]}])
            container, = pod["containers"]
            self.assertEqual(container["image"],
                             f"cr.pingcap.net/infra/kubernetes/autoscaling/vpa-{part}:1.8.1@sha256:{digest}")
            args = container["args"]
            self.assertIn("--vpa-object-namespace=jenkins", args)
            self.assertIn("--feature-gates=InPlace=true", args)
            if part == "updater":
                self.assertIn("--use-admission-controller-status=false", args)
                self.assertIn("--in-place-skip-disruption-budget=true", args)
            else:
                self.assertIn("--recommender-name=" + NAME, args)

    def test_writes_are_scoped(self):
        bindings = [obj for (k, _), obj in self.resources.items() if k == "RoleBinding"]
        self.assertEqual({b["metadata"]["name"] for b in bindings},
                         {NAME + "-reader", NAME + "-updater", NAME + "-recommender"})
        for b in bindings:
            role = b["metadata"]["name"]
            self.assertEqual(b["roleRef"]["kind"], "Role")
            self.assertEqual(b["roleRef"]["name"], role)
            accounts = [NAME + "-" + p for p in PINS] if role.endswith("-reader") else [role]
            self.assertCountEqual(b["subjects"], [{"kind": "ServiceAccount", "name": sa,
                                                   "namespace": "jenkins"} for sa in accounts])
            writes = set()
            for rule in self.resources["Role", role]["rules"]:
                for verb in set(rule["verbs"]) - {"get", "list", "watch"}:
                    for resource in rule["resources"]:
                        writes.add((resource, verb, tuple(rule.get("resourceNames", []))))
            if role.endswith("-updater"):
                self.assertEqual(writes, {(r, "patch", ("jenkins-staging-0",)) for r in ("pods", "pods/resize")})
            elif role.endswith("-reader"):
                self.assertEqual(writes, {("events", v, ()) for v in ("create", "patch", "update")})
            else:
                cp = "verticalpodautoscalercheckpoints"
                keys = (NAME + "-jenkins", NAME + "-config-reload")
                self.assertEqual(writes, {("verticalpodautoscalers/status", "patch", (NAME,)),
                                          (cp, "create", ()), (cp, "patch", keys), (cp, "delete", keys)})


class ProductionVPATest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name = "jenkins-prod-vpa"
        cls.flux = render(ROOT)["Kustomization", cls.name]["spec"]
        cls.resources = render(cls.flux["path"])
        cls.staging = render(ROOT / "staging-vpa")

    def test_reuse_recommender_without_a_production_writer(self):
        self.assertEqual(self.flux["dependsOn"], [{"name": NAME}])
        self.assertTrue(self.flux["prune"])
        self.assertEqual(set(self.resources), {
            ("VerticalPodAutoscaler", self.name),
            ("Role", self.name), ("RoleBinding", self.name),
        })
        for obj in self.resources.values():
            self.assertEqual(obj["metadata"]["namespace"], "jenkins")
        policy = self.resources["VerticalPodAutoscaler", self.name]["spec"]
        self.assertEqual(policy["targetRef"], {
            "apiVersion": "apps/v1", "kind": "StatefulSet", "name": "jenkins"})
        self.assertEqual(policy["recommenders"], [{"name": NAME}])
        self.assertEqual(policy["updatePolicy"], {"updateMode": "Off"})
        self.assertEqual(policy["resourcePolicy"]["containerPolicies"], [
            {"containerName": "jenkins", "mode": "Auto", "controlledResources": ["cpu"],
             "controlledValues": "RequestsOnly"},
            {"containerName": "*", "mode": "Off"},
        ])

    def test_only_recommender_may_write_production_status_and_checkpoints(self):
        binding = self.resources["RoleBinding", self.name]
        pod = self.staging["Deployment", NAME + "-recommender"]["spec"]["template"]["spec"]
        self.assertEqual(binding["roleRef"], {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": self.name})
        self.assertEqual(binding["subjects"], [
            {"kind": "ServiceAccount", "name": pod["serviceAccountName"], "namespace": "jenkins"}])
        self.assertCountEqual(self.resources["Role", self.name]["rules"], [
            {"apiGroups": ["autoscaling.k8s.io"], "resources": ["verticalpodautoscalers/status"],
             "resourceNames": [self.name], "verbs": ["get", "patch"]},
            {"apiGroups": ["autoscaling.k8s.io"], "resources": ["verticalpodautoscalercheckpoints"],
             "resourceNames": [self.name + "-jenkins", self.name + "-config-reload"],
             "verbs": ["patch", "delete"]},
        ])
