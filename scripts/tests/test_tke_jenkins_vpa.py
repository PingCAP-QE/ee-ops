"""Exercise the Flux entry point and the rendered VPA components, including effective RBAC."""
import hashlib
import json
from pathlib import Path
from string import Template
import subprocess
import unittest


ROOT = Path("apps/tencentcloud/jenkins")
INFRA = Path("infrastructure/tencentcloud/vpa")
ENVIRONMENTS = ("staging", "prod")
PINS = {
    "recommender": "edf874b830984d1df9d60f839874eba42de3465051922b929754edc42ea0f69b",
    "updater": "b4a03d56131cc6f6c44cd91982b6db5961496f18b9bc24abe1c4b6160aefe04a",
}


def render(path, variables=None):
    data = subprocess.check_output(["kustomize", "build", path])
    if variables:
        data = Template(data.decode()).substitute(variables).encode()
    docs = subprocess.check_output(["yq", "eval-all", "-j", "[.]", "-"], input=data)
    return {(o["kind"], o["metadata"]["name"]): o for o in json.loads(docs)}


def writes(role):
    return {(resource, verb, tuple(rule.get("resourceNames", [])))
            for rule in role["rules"] for resource in rule["resources"]
            for verb in set(rule["verbs"]) - {"get", "list", "watch"}}


class JenkinsVPATest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.apps = render(ROOT)
        cls.infra = render(INFRA)
        cls.common = render(cls.infra["Kustomization", "vpa-common"]["spec"]["path"])

    def test_flux_ownership(self):
        names = {"vpa-common", "vpa-updater"} | {"vpa-recommender-" + env for env in ENVIRONMENTS}
        self.assertEqual(set(self.infra), {("Kustomization", n) for n in names})
        for (_, name), obj in self.infra.items():
            self.assertEqual(obj["metadata"]["namespace"], "infra")
            spec = obj["spec"]
            common = name == "vpa-common"
            self.assertTrue(spec["prune"])
            self.assertEqual(spec["dependsOn"], [{"name": "external-secrets-post" if common else "vpa-common"}])
            check, = spec["healthChecks"]
            self.assertEqual(check["namespace"], "infra")
            self.assertEqual((check["kind"], check["name"]),
                             ("ExternalSecret", "vpa-pull") if common else ("Deployment", name))

    def test_shared_resources(self):
        crds = {("CustomResourceDefinition", name + ".autoscaling.k8s.io")
                for name in ("verticalpodautoscalers", "verticalpodautoscalercheckpoints")}
        self.assertEqual(set(self.common), crds | {("ExternalSecret", "vpa-pull"), ("Role", "vpa-reader")})
        for key in crds:
            annotations = self.common[key]["metadata"]["annotations"]
            self.assertEqual(annotations["kustomize.toolkit.fluxcd.io/prune"], "disabled")
        raw = (INFRA / "common/vpa-v1-crd-gen.yaml").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "2916e9b8e0699375ed8eca8af81e00c5a8cf9d68a70b4796e24d43794838d623")
        reader = self.common["Role", "vpa-reader"]
        self.assertEqual(reader["metadata"]["namespace"], "jenkins")
        self.assertEqual(writes(reader), {("events", v, ()) for v in ("create", "patch", "update")})
        self.assertEqual(self.common["ExternalSecret", "vpa-pull"]["metadata"]["namespace"], "infra")

    def test_pull_secret_only_projects_zot(self):
        spec = self.common["ExternalSecret", "vpa-pull"]["spec"]
        self.assertEqual(spec["data"], [{"secretKey": "data", "remoteRef": {
            "key": "ci_registry_auth_dockerconfig_json"}}])
        template = spec["target"]["template"]
        self.assertEqual(template["type"], "kubernetes.io/dockerconfigjson")
        self.assertEqual(template["data"], {".dockerconfigjson":
            '{{- $cfg := .data | fromJson -}} {{ dict "auths" (pick $cfg.auths "cr.pingcap.net") | toJson }}'})

    def check_component(self, name, part):
        flux = self.infra["Kustomization", name]["spec"]
        self.assertEqual(flux["path"], f"./{INFRA}/{part}")
        variables = flux.get("postBuild", {}).get("substitute")
        resources = render(flux["path"], variables)
        self.assertEqual(set(resources), {("Deployment", name), ("ServiceAccount", name), ("Role", name),
                                          ("RoleBinding", name), ("RoleBinding", name + "-reader")})
        for (kind, _), obj in resources.items():
            expected = "jenkins" if kind in ("Role", "RoleBinding") else "infra"
            self.assertEqual(obj["metadata"]["namespace"], expected)
            if kind == "Role":
                for rule in obj["rules"]:
                    self.assertFalse({"*", "secrets"}.intersection(rule["resources"]))
        for suffix, role in [("", name), ("-reader", "vpa-reader")]:
            binding = resources["RoleBinding", name + suffix]
            self.assertEqual(binding["roleRef"]["kind"], "Role")
            self.assertEqual(binding["roleRef"]["name"], role)
            self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": name, "namespace": "infra"}])
        deployment = resources["Deployment", name]["spec"]
        self.assertEqual(deployment["replicas"], 1)
        self.assertEqual(deployment["strategy"]["type"], "Recreate")
        pod = deployment["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], name)
        secret = self.common["ExternalSecret", "vpa-pull"]["spec"]["target"]["name"]
        self.assertEqual(pod["imagePullSecrets"], [{"name": secret}])
        container, = pod["containers"]
        self.assertEqual(container["image"],
                         f"cr.pingcap.net/infra/kubernetes/autoscaling/vpa-{part}:1.8.1@sha256:{PINS[part]}")
        args = container["args"]
        self.assertIn("--vpa-object-namespace=jenkins", args)
        self.assertIn("--feature-gates=InPlace=true", args)
        self.assertIn("--leader-elect=false", args)
        return args, writes(resources["Role", name])

    def test_updater_only_patches_staging(self):
        args, grants = self.check_component("vpa-updater", "updater")
        self.assertIn("--use-admission-controller-status=false", args)
        self.assertIn("--in-place-skip-disruption-budget=true", args)
        self.assertEqual(grants, {(r, "patch", ("jenkins-staging-0",)) for r in ("pods", "pods/resize")})

    def test_named_recommenders(self):
        for env in ENVIRONMENTS:
            with self.subTest(env=env):
                name = "vpa-recommender-" + env
                policy = f"jenkins-{env}-vpa"
                args, grants = self.check_component(name, "recommender")
                self.assertIn("--recommender-name=" + policy, args)
                params = self.infra["Kustomization", name]["spec"]["postBuild"]["substitute"]
                self.assertIn("--recommender-interval=" + params["VPA_INTERVAL"], args)
                self.assertIn("--target-cpu-percentile=" + params["VPA_CPU_PERCENTILE"], args)
                self.assertIn("--cpu-histogram-decay-half-life=" + params["VPA_CPU_HALF_LIFE"], args)
                cp = "verticalpodautoscalercheckpoints"
                keys = (policy + "-jenkins", policy + "-config-reload")
                self.assertEqual(grants, {("verticalpodautoscalers/status", "patch", (policy,)),
                                          (cp, "create", ()), (cp, "patch", keys), (cp, "delete", keys)})

    def policy(self, env):
        name = f"jenkins-{env}-vpa"
        flux = self.apps["Kustomization", name]["spec"]
        self.assertTrue(flux["prune"])
        self.assertEqual(flux["path"], f"./{ROOT}/{env}-vpa")
        deps = [{"name": "jenkins-release"}, {"namespace": "infra", "name": "vpa-recommender-" + env}]
        if env == "staging":
            deps.append({"namespace": "infra", "name": "vpa-updater"})
        self.assertCountEqual(flux["dependsOn"], deps)
        resources = render(flux["path"])
        self.assertEqual(set(resources), {("VerticalPodAutoscaler", name)})
        policy = resources["VerticalPodAutoscaler", name]
        self.assertEqual(policy["metadata"]["namespace"], "jenkins")
        self.assertEqual(policy["spec"]["recommenders"], [{"name": name}])
        return policy["spec"]

    def test_staging_cpu_only(self):
        spec = self.policy("staging")
        self.assertEqual(spec["targetRef"], {"kind": "StatefulSet", "apiVersion": "apps/v1",
                                             "name": "jenkins-staging"})
        self.assertEqual(spec["updatePolicy"], {"updateMode": "InPlace", "minReplicas": 1})
        self.assertEqual(spec["resourcePolicy"]["containerPolicies"], [
            {"containerName": "jenkins", "mode": "Auto", "controlledResources": ["cpu"],
             "controlledValues": "RequestsAndLimits", "minAllowed": {"cpu": "500m"},
             "maxAllowed": {"cpu": "1"}},
            {"containerName": "*", "mode": "Off"},
        ])

    def test_production_recommendations_only(self):
        spec = self.policy("prod")
        self.assertEqual(spec["targetRef"], {
            "apiVersion": "apps/v1", "kind": "StatefulSet", "name": "jenkins"})
        self.assertEqual(spec["updatePolicy"], {"updateMode": "Off"})
        self.assertEqual(spec["resourcePolicy"]["containerPolicies"], [
            {"containerName": "jenkins", "mode": "Auto", "controlledResources": ["cpu"],
             "controlledValues": "RequestsOnly"},
            {"containerName": "*", "mode": "Off"},
        ])
