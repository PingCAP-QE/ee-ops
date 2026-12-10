"""Exercise the Stage-B guard through real offline Flux rendering and mutations."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
APP = Path("apps/gcp/ci-dashboard")
GUARD = Path("scripts/check_ci_dashboard_auth_config.sh")
GATEWAY = Path("infrastructure/gcp/gateways/config")


def yaml_object(file):
    return json.loads(subprocess.check_output(["yq", "eval", "--tojson", ".", str(file)], text=True))


def api_env(release):
    return next(item for item in release["spec"]["values"]["env"]
                if item["name"] == "CI_DASHBOARD_API_CLIENTS_JSON")


def register_fixture(root, directory, name, obj):
    file = root / directory / "kustomization.yaml"
    config = yaml_object(file)
    config.setdefault("resources", []).append(name)
    file.write_text(json.dumps(config))
    (root / directory / name).write_text(json.dumps(obj))


class DashboardAuthConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = {}
        for file in (REPO / APP).glob("*.yaml"):
            output = subprocess.check_output([
                "yq", "eval-all", "--tojson", "-I=0", "--no-doc", ".", str(file),
            ], text=True)
            cls.documents[file.name] = [json.loads(line) for line in output.splitlines()]
        cls.scope_files = {file.relative_to(REPO): file.read_text() for file in (
            REPO / "clusters/gcp/02-apps.yaml",
            REPO / "infrastructure/gcp/gateways/gateway-config.yaml",
            *(REPO / GATEWAY).glob("*.yaml"),
        )}

    def check(self, filename=None, mutate=None, prepare=None, verify=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / APP).mkdir(parents=True)
            (root / "scripts").mkdir()
            shutil.copyfile(REPO / GUARD, root / GUARD)
            for path, content in self.scope_files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(content)
            (root / "apps/gcp/kustomization.yaml").write_text(json.dumps({"resources": ["ci-dashboard"]}))
            documents = copy.deepcopy(self.documents)
            if mutate:
                mutate(documents[filename][0])
            for name, objects in documents.items():
                (root / APP / name).write_text("\n---\n".join(map(json.dumps, objects)))
            if prepare:
                prepare(root)
            result = subprocess.run(["bash", str(root / GUARD)], capture_output=True, text=True)
            if verify:
                verify(root)
            return result

    def test_app_only_env_stage_b(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Stage B", result.stdout)

    def test_render_preserves_backups_and_accepts_read_only_sources(self):
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                before = {}

                def snapshot(root):
                    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mode & 0o777)
                            for path in root.rglob("*") if path.is_file()}

                def prepare(root):
                    for directory in (Path("apps/gcp"), GATEWAY):
                        (root / directory / "kustomization.yaml.original").write_text(
                            "pre-existing developer backup: " + str(directory))
                        if read_only:
                            for path in (root / directory).rglob("*"):
                                path.chmod(0o555 if path.is_dir() else 0o444)
                            (root / directory).chmod(0o555)
                    before.update(snapshot(root))

                def verify(root):
                    try:
                        self.assertEqual(snapshot(root), before)
                    finally:
                        for path in root.rglob("*"):
                            path.chmod(0o700 if path.is_dir() else 0o600)

                result = self.check(prepare=prepare, verify=verify)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unsafe_source_mutations_rejected(self):
        def literal_api_env(d):
            item = api_env(d)
            item.pop("valueFrom")
            item["value"] = "[]"

        cases = [
            ("api-clients-secret.yaml", "wrong store", lambda d: d["spec"]["secretStoreRef"].update(name="other")),
            ("api-clients-secret.yaml", "OAuth source", lambda d: d["spec"]["dataFrom"][0]["extract"].update(key="google-oauth2-client-ee-apps")),
            ("api-clients-secret.yaml", "raw caller source", lambda d: d["spec"]["dataFrom"][0]["extract"].update(key="flaky-raw-key")),
            ("api-clients-secret.yaml", "wrong target", lambda d: d["spec"]["target"].update(name="wrong")),
            ("api-clients-secret.yaml", "wrong namespace", lambda d: d["metadata"].update(namespace="infra")),
            ("api-clients-secret.yaml", "literal data", lambda d: d["spec"].update(data=[{"secretKey": "clients.json", "remoteRef": {"key": "other"}}])),
            ("release.yaml", "missing API env", lambda d: d["spec"]["values"]["env"].remove(api_env(d))),
            ("release.yaml", "literal API env", literal_api_env),
            ("release.yaml", "literal plus reference", lambda d: api_env(d).update(value="[]")),
            ("release.yaml", "optional API env", lambda d: api_env(d)["valueFrom"]["secretKeyRef"].update(optional=True)),
            ("release.yaml", "explicit nonoptional API env", lambda d: api_env(d)["valueFrom"]["secretKeyRef"].update(optional=False)),
            ("release.yaml", "wrong API Secret", lambda d: api_env(d)["valueFrom"]["secretKeyRef"].update(name="other")),
            ("release.yaml", "wrong API key", lambda d: api_env(d)["valueFrom"]["secretKeyRef"].update(key="other")),
            ("release.yaml", "duplicate API env", lambda d: d["spec"]["values"]["env"].append(copy.deepcopy(api_env(d)))),
            ("release.yaml", "other app field", lambda d: d["spec"]["values"].update(extraVolumes=[{"name": "config", "secret": {"secretName": "ci-dashboard-api-clients"}}])),
            ("release.yaml", "other app metadata", lambda d: d["metadata"].update(annotations={"config": "ci-dashboard-api-clients"})),
            ("release.yaml", "other app env reference", lambda d: d["spec"]["values"]["env"].append({"name": "OTHER", "valueFrom": {"secretKeyRef": {"name": "ci-dashboard-api-clients", "key": "clients.json"}}})),
            ("release.yaml", "envFrom", lambda d: d["spec"]["values"].setdefault("secretEnvFrom", []).append("ci-dashboard-api-clients")),
            ("release.yaml", "dev bypass", lambda d: d["spec"]["values"]["env"].append({"name": "CI_DASHBOARD_AUTH_DISABLED", "value": "true"})),
            ("release.yaml", "wrong client", lambda d: next(e for e in d["spec"]["values"]["env"] if e["name"] == "CI_DASHBOARD_OIDC_CLIENT_ID")["valueFrom"]["secretKeyRef"].update(key="other")),
            ("release.yaml", "wildcard domain", lambda d: next(e for e in d["spec"]["values"]["env"] if e["name"] == "CI_DASHBOARD_OIDC_HOSTED_DOMAINS").update(value="*")),
            ("security-policy.yaml", "wrong header", lambda d: d["spec"]["oidc"]["forwardIDToken"].update(header="X-Email")),
            ("security-policy.yaml", "passThrough", lambda d: d["spec"]["oidc"].update(passThroughAuthHeader=True)),
            ("security-policy.yaml", "JWT browser", lambda d: d["spec"].update(jwt={"optional": True})),
            ("security-policy.yaml", "no CSRF", lambda d: d["spec"].pop("csrf")),
            ("security-policy.yaml", "unencrypted session", lambda d: d["spec"]["oidc"].update(disableTokenEncryption=True)),
            ("security-policy.yaml", "wrong issuer", lambda d: d["spec"]["oidc"]["provider"].update(issuer="https://other.invalid")),
            ("security-policy.yaml", "machine target", lambda d: d["spec"]["targetRefs"].append({"kind": "HTTPRoute", "name": "ci-dashboard-machine-api"})),
            ("kustomization.yaml", "unregistered Secret", lambda d: d["resources"].remove("api-clients-secret.yaml")),
            ("kustomization.yaml", "unregistered flaky route", lambda d: d["resources"].remove("flaky-read-route.yaml")),
            ("release.yaml", "disabled primary route", lambda d: d["spec"]["values"]["httpRoute"].update(enabled=False)),
            ("release.yaml", "empty Helm postrender", lambda d: d["spec"].update(postRenderers=[])),
            ("release.yaml", "postrender removes alias", lambda d: d["spec"].update(postRenderers=[{"kustomize": {"patches": [{"target": {"kind": "HTTPRoute", "name": "ci-dashboard"}, "patch": json.dumps([{"op": "remove", "path": "/spec/hostnames/1"}])}]}}])),
            ("release.yaml", "primary machine prefix", lambda d: d["spec"]["values"]["httpRoute"]["rules"][0]["matches"].append({"path": {"type": "PathPrefix", "value": "/dashboard-api"}})),
            ("release.yaml", "primary machine slash prefix", lambda d: d["spec"]["values"]["httpRoute"]["rules"][0]["matches"].append({"path": {"type": "PathPrefix", "value": "/dashboard-api/"}})),
            ("flaky-read-route.yaml", "browser prefix", lambda d: d["spec"]["rules"][0]["matches"][0]["path"].update(type="PathPrefix")),
            ("flaky-read-route.yaml", "browser HEAD", lambda d: d["spec"]["rules"][0]["matches"][0].update(method="HEAD")),
            ("flaky-read-route.yaml", "wrong browser rewrite", lambda d: d["spec"]["rules"][0]["filters"][0]["urlRewrite"]["path"].update(replaceFullPath="/api/v1/pages/cost")),
        ]
        for filename, label, mutate in cases:
            with self.subTest(filename=filename, label=label):
                result = self.check(filename, mutate)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("FAIL:", result.stderr)

    def test_job_api_config_rejected(self):
        for name in ("cronjobs.yaml", "jenkins-worker.yaml", "pod-watcher.yaml"):
            def mutate(d):
                template = d["spec"]["jobTemplate"]["spec"]["template"] if d["kind"] == "CronJob" else d["spec"]["template"]
                template["spec"]["containers"][0].setdefault("envFrom", []).append(
                    {"secretRef": {"name": "ci-dashboard-api-clients"}})
            with self.subTest(name=name):
                result = self.check(name, mutate)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Stage B must not consume", result.stderr)

    def test_effective_patches_rejected(self):
        cases = [
            ("HelmRelease", "ci-dashboard", "/spec/values/env/-", {"name": "CI_DASHBOARD_API_CLIENTS_JSON", "value": "[]"}),
            ("HelmRelease", "ci-dashboard", "/spec/values/env/-", {"name": "CI_DASHBOARD_AUTH_DISABLED", "value": "true"}),
            ("HelmRelease", "ci-dashboard", "/spec/values/extraVolumes", [{"name": "config", "secret": {"secretName": "ci-dashboard-api-clients"}}]),
            ("HelmRelease", "ci-dashboard", "/metadata/annotations", {"consumer": "ci-dashboard-api-clients"}),
            ("HelmRelease", "ci-dashboard", "/spec/postRenderers", []),
            ("ExternalSecret", "ci-dashboard-api-clients", "/spec/dataFrom/0/extract/key", "flaky-raw-key"),
            ("ExternalSecret", "ci-dashboard-oidc", "/spec/target/name", "wrong"),
            ("HTTPRoute", "ci-dashboard-flaky-read", "/spec/hostnames/0", "other.invalid"),
            ("SecurityPolicy", "ci-dashboard-oidc", "/spec/oidc/disableTokenEncryption", True),
        ]
        for kind, name, path, value in cases:
            def prepare(root):
                file = root / "apps/gcp/kustomization.yaml"
                config = yaml_object(file)
                config["patches"] = [{"target": {"kind": kind, "name": name},
                    "patch": json.dumps([{"op": "add", "path": path, "value": value}])}]
                file.write_text(json.dumps(config))
            with self.subTest(kind=kind, path=path):
                result = self.check(prepare=prepare)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("effective", result.stderr)

    def test_effective_external_consumer_rejected(self):
        for directory in (Path("apps/gcp"), GATEWAY):
            def prepare(root):
                register_fixture(root, directory, "consumer.yaml", {
                    "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "unexpected-consumer"},
                    "spec": {"selector": {"matchLabels": {"app": "unexpected-consumer"}},
                             "template": {"metadata": {"labels": {"app": "unexpected-consumer"}},
                                          "spec": {"containers": [{"name": "worker", "image": "busybox:1",
                                              "envFrom": [{"secretRef": {"name": "ci-dashboard-api-clients"}}]}]}}}})
            with self.subTest(directory=str(directory)):
                result = self.check(prepare=prepare)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("effective resources", result.stderr)

    def test_effective_configmap_envfrom_rejected(self):
        for variable, value in [("CI_DASHBOARD_API_CLIENTS_JSON", "[]"),
                                ("CI_DASHBOARD_AUTH_DISABLED", "true")]:
            def prepare(root):
                register_fixture(root, Path("apps/gcp"), "config.yaml", {
                    "apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": "indirect-api-config", "namespace": "apps"},
                    "data": {variable: value}})
                consumer = copy.deepcopy(self.documents["jenkins-worker.yaml"][0])
                consumer["metadata"]["name"] = "indirect-consumer"
                consumer["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [
                    {"configMapRef": {"name": "indirect-api-config"}}]
                register_fixture(root, Path("apps/gcp"), "consumer.yaml", consumer)
            with self.subTest(variable=variable):
                result = self.check(prepare=prepare)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("effective resources", result.stderr)

    def test_machine_routes_rejected_after_registration(self):
        cases = [
            ("ci-dashboard-machine-api", "/anything", "other"),
            ("ci-dashboard-machine-flaky-pages", "/anything", "other"),
            ("renamed-machine", "/dashboard-api/v1/flaky/trend", "other"),
            ("renamed-machine", "/dashboard-api", "other"),
            ("renamed-machine", "/unexpected", "ci-dashboard"),
        ]
        for directory in (Path("apps/gcp"), GATEWAY):
            for name, path, backend in cases:
                def prepare(root):
                    register_fixture(root, directory, "route.yaml", {
                        "apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
                        "metadata": {"name": name, "namespace": "apps"},
                        "spec": {"parentRefs": [{"name": "eg-internal", "namespace": "infra"}],
                                 "hostnames": ["prow.tidb.net"], "rules": [{
                                     "matches": [{"method": "GET", "path": {"type": "Exact", "value": path}}],
                                     "backendRefs": [{"name": backend, "namespace": "apps", "port": 80}]}]}})
                with self.subTest(directory=str(directory), name=name, backend=backend):
                    result = self.check(prepare=prepare)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("Stage B must not", result.stderr)

    def test_required_effective_resources_cannot_be_deleted(self):
        for kind, name, version in [
            ("ExternalSecret", "ci-dashboard-oidc", "external-secrets.io/v1"),
            ("ExternalSecret", "ci-dashboard-api-clients", "external-secrets.io/v1"),
            ("HTTPRoute", "ci-dashboard-flaky-read", "gateway.networking.k8s.io/v1"),
        ]:
            def prepare(root):
                file = root / "apps/gcp/kustomization.yaml"
                config = yaml_object(file)
                config["patches"] = [{"target": {"kind": kind, "name": name}, "patch": json.dumps({
                    "$patch": "delete", "apiVersion": version, "kind": kind,
                    "metadata": {"name": name, "namespace": "apps"}})}]
                file.write_text(json.dumps(config))
            with self.subTest(kind=kind, name=name):
                result = self.check(prepare=prepare)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("expected one effective", result.stderr)

    def test_postbuild_presence_requires_review(self):
        for path in ("clusters/gcp/02-apps.yaml", "infrastructure/gcp/gateways/gateway-config.yaml"):
            for value in ({}, None, {"substitute": {"REVIEW_FIXTURE": "unused"}}):
                def prepare(root):
                    file = root / path
                    config = yaml_object(file)
                    config["spec"]["postBuild"] = value
                    file.write_text(json.dumps(config))
                with self.subTest(path=path, value=value):
                    result = self.check(prepare=prepare)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("review any Flux postBuild addition", result.stderr)

    def test_dashboard_envfrom_prefix_rejected(self):
        for filename in ("cronjobs.yaml", "jenkins-worker.yaml", "pod-watcher.yaml"):
            def mutate(d):
                template = d["spec"]["jobTemplate"]["spec"]["template"] if d["kind"] == "CronJob" else d["spec"]["template"]
                template["spec"]["containers"][0].setdefault("envFrom", []).append({
                    "prefix": "CI_DASHBOARD_", "configMapRef": {"name": "partial-config"}})
            with self.subTest(filename=filename):
                result = self.check(filename, mutate)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("envFrom prefixes", result.stderr)

        def prepare(root):
            register_fixture(root, Path("apps/gcp"), "config.yaml", {
                "apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": "partial-config", "namespace": "apps"},
                "data": {"API_CLIENTS_JSON": "[]"}})
            file = root / "apps/gcp/kustomization.yaml"
            config = yaml_object(file)
            config["patches"] = [{"target": {"kind": "Deployment", "name": "ci-dashboard-jenkins-worker"},
                "patch": json.dumps([{"op": "add", "path": "/spec/template/spec/containers/0/envFrom/-",
                                      "value": {"prefix": "CI_DASHBOARD_", "configMapRef": {"name": "partial-config"}}}])}]
            file.write_text(json.dumps(config))
        result = self.check(prepare=prepare)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("effective Dashboard envFrom prefixes", result.stderr)

    def test_unregistered_route_is_not_effective(self):
        def prepare(root):
            (root / GATEWAY / "unused.yaml").write_text(json.dumps({
                "apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
                "metadata": {"name": "ci-dashboard-machine-api", "namespace": "apps"},
                "spec": {"hostnames": ["prow.tidb.net"]}}))
        result = self.check(prepare=prepare)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
