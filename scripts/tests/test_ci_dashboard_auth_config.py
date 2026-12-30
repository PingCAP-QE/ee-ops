"""Exercise the same-URL API-key guard through real offline Flux rendering and mutations."""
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

    def check(self, filename=None, mutate=None, prepare=None, verify=None, extra=None):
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
            if extra:
                extra = copy.deepcopy(extra)
                extra.setdefault("apiVersion", "gateway.envoyproxy.io/v1alpha1")
                spec = extra.get("spec", {})
                targets = spec.get("targetRefs", []) + spec.get("targetSelectors", [])
                if "targetRef" in spec:
                    targets.append(spec["targetRef"])
                directory = GATEWAY if any(t.get("kind") == "Gateway" for t in targets) else APP
                register_fixture(root, directory, "extra.yaml", extra)
            if prepare:
                prepare(root)
            result = subprocess.run(["bash", str(root / GUARD)], capture_output=True, text=True)
            if verify:
                verify(root)
            return result

    def test_app_only_env_same_url_routes(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("17-path", result.stdout)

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
            ("api-key-policy.yaml", "accept malformed keys", lambda d:
             d["spec"]["authorization"]["rules"][0].update(cel="true")),
            ("api-key-policy.yaml", "missing key route", lambda d: d["spec"]["targetRefs"].pop()),
            ("security-policy.yaml", "wrong header", lambda d: d["spec"]["oidc"]["forwardIDToken"].update(header="X-Email")),
            ("security-policy.yaml", "passThrough", lambda d: d["spec"]["oidc"].update(passThroughAuthHeader=True)),
            ("security-policy.yaml", "optional JWT", lambda d: d["spec"]["jwt"].update(optional=True)),
            ("security-policy.yaml", "fail open", lambda d: d["spec"]["jwt"].update(failOpen=True)),
            ("security-policy.yaml", "extra issuer", lambda d: d["spec"]["jwt"]["providers"].append({})),
            ("security-policy.yaml", "missing ID token source", lambda d: d["spec"]["jwt"]["providers"][0].pop("extractFrom")),
            ("security-policy.yaml", "no authorization", lambda d: d["spec"].pop("authorization")),
            ("security-policy.yaml", "default allow", lambda d: d["spec"]["authorization"].update(defaultAction="Allow")),
            ("security-policy.yaml", "wrong Workspace", lambda d:
                d["spec"]["authorization"]["rules"][0]["principal"]["jwt"]["claims"][0].update(values=["other.test"])),
            ("security-policy.yaml", "allow writes", lambda d:
                d["spec"]["authorization"]["rules"][0]["operation"]["methods"].extend(["POST", "PUT"])),
            ("security-policy.yaml", "no CSRF", lambda d: d["spec"].pop("csrf")),
            ("security-policy.yaml", "unencrypted session", lambda d: d["spec"]["oidc"].update(disableTokenEncryption=True)),
            ("security-policy.yaml", "wrong issuer", lambda d: d["spec"]["oidc"]["provider"].update(issuer="https://other.invalid")),
            ("security-policy.yaml", "machine target", lambda d: d["spec"]["targetRefs"].append({"kind": "HTTPRoute", "name": "ci-dashboard-machine-api"})),
            ("kustomization.yaml", "unregistered Secret", lambda d: d["resources"].remove("api-clients-secret.yaml")),
            ("kustomization.yaml", "unregistered flaky route", lambda d: d["resources"].remove("flaky-read-route.yaml")),
            ("release.yaml", "browser ID token stripped", lambda d: d["spec"]["values"]["httpRoute"]["rules"][0]["filters"][1]["requestHeaderModifier"]["remove"].append("X-CI-Dashboard-ID-Token")),
            ("release.yaml", "disabled primary route", lambda d: d["spec"]["values"]["httpRoute"].update(enabled=False)),
            ("release.yaml", "empty Helm postrender", lambda d: d["spec"].update(postRenderers=[])),
            ("release.yaml", "postrender removes alias", lambda d: d["spec"].update(postRenderers=[{"kustomize": {"patches": [{"target": {"kind": "HTTPRoute", "name": "ci-dashboard"}, "patch": json.dumps([{"op": "remove", "path": "/spec/hostnames/1"}])}]}}])),
            ("release.yaml", "primary machine prefix", lambda d: d["spec"]["values"]["httpRoute"]["rules"][0]["matches"].append({"path": {"type": "PathPrefix", "value": "/dashboard-api"}})),
            ("release.yaml", "primary machine slash prefix", lambda d: d["spec"]["values"]["httpRoute"]["rules"][0]["matches"].append({"path": {"type": "PathPrefix", "value": "/dashboard-api/"}})),
            ("flaky-read-route.yaml", "browser ID token stripped", lambda d: d["spec"]["rules"][0]["filters"][1]["requestHeaderModifier"]["remove"].append("X-CI-Dashboard-ID-Token")),
            ("flaky-read-route.yaml", "browser prefix", lambda d: d["spec"]["rules"][0]["matches"][0]["path"].update(type="PathPrefix")),
            ("flaky-read-route.yaml", "browser HEAD", lambda d: d["spec"]["rules"][0]["matches"][0].update(method="HEAD")),
            ("flaky-read-route.yaml", "wrong browser rewrite", lambda d: d["spec"]["rules"][0]["filters"][0]["urlRewrite"]["path"].update(replaceFullPath="/api/v1/pages/cost")),
        ]
        route_cases = [
            ("prefix", lambda d: d["spec"]["rules"][0]["matches"][0]["path"].update(type="PathPrefix")),
            ("HEAD", lambda d: d["spec"]["rules"][0]["matches"][0].update(method="HEAD")),
            ("methodless", lambda d: d["spec"]["rules"][0]["matches"][0].pop("method")),
            ("no header", lambda d: d["spec"]["rules"][0]["matches"][0].pop("headers")),
            ("empty bypass", lambda d: d["spec"]["rules"][0]["matches"][0]["headers"][0].update(value=".+")),
            ("Exact header", lambda d: d["spec"]["rules"][0]["matches"][0]["headers"][0].update(type="Exact")),
            ("missing endpoint", lambda d: d["spec"]["rules"].pop()),
            ("extra endpoint", lambda d: d["spec"]["rules"].append(copy.deepcopy(d["spec"]["rules"][0]))),
            ("ID token forwarding", lambda d: d["spec"]["rules"][0]["filters"][1]["requestHeaderModifier"].update(remove=["Cookie"])),
            ("Cookie forwarding", lambda d: d["spec"]["rules"][0]["filters"][1]["requestHeaderModifier"].update(remove=["X-CI-Dashboard-ID-Token"])),
            ("wrong rewrite", lambda d: d["spec"]["rules"][0]["filters"][0]["urlRewrite"]["path"].update(replaceFullPath="/api/v1/pages/cost")),
            ("retry", lambda d: d["spec"]["rules"][0].update(retry={"attempts": 1})),
            ("timeout", lambda d: d["spec"]["rules"][0].update(timeouts={"request": "15s"})),
            ("unexpected legacy host", lambda d: d["spec"]["hostnames"].append("prow.tidb.net")),
            ("missing alias host", lambda d: d["spec"]["hostnames"].remove("prow.pingcap.net")),
            ("unapproved host", lambda d: d["spec"]["hostnames"].append("other.invalid")),
            ("wrong gateway", lambda d: d["spec"]["parentRefs"][0].update(name="other")),
            ("wrong backend", lambda d: d["spec"]["rules"][0]["backendRefs"][0].update(name="other")),
            ("policy exemption", lambda d: d["metadata"].update(
                annotations={"authz.pingcap.net/exempt": "bypass"})),
            ("pending", lambda d: d["metadata"].setdefault("annotations", {}).update({"authz.pingcap.net/pending": "later"})),
            ("wrong identity", lambda d: d["metadata"].update(name="renamed")),
        ]
        for route in ("api-key-read-route.yaml", "api-key-pages-route.yaml"):
            cases += [(route, label, mutate) for label, mutate in route_cases]
            cases.append(("kustomization.yaml", "unregistered " + route,
                          lambda d, route=route: d["resources"].remove(route)))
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
                self.assertIn("must not consume", result.stderr)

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
        for name in ("ci-dashboard-key-read", "ci-dashboard-key-pages"):
            cases += [
                ("HTTPRoute", name, "/spec/rules/0/matches/0/headers/0/value", ".+"),
                ("HTTPRoute", name, "/spec/rules/0/matches/0/headers", []),
                ("HTTPRoute", name, "/metadata/annotations", {"authz.pingcap.net/exempt": "bypass"}),
                ("HTTPRoute", name, "/spec/hostnames/1", "other.invalid"),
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
                    self.assertIn("must not", result.stderr)

    def test_required_effective_resources_cannot_be_deleted(self):
        for kind, name, version in [
            ("ExternalSecret", "ci-dashboard-oidc", "external-secrets.io/v1"),
            ("ExternalSecret", "ci-dashboard-api-clients", "external-secrets.io/v1"),
            ("HTTPRoute", "ci-dashboard-flaky-read", "gateway.networking.k8s.io/v1"),
            ("HTTPRoute", "ci-dashboard-key-read", "gateway.networking.k8s.io/v1"),
            ("HTTPRoute", "ci-dashboard-key-pages", "gateway.networking.k8s.io/v1"),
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

    def test_policy_refs_and_effective_namespace_rejected(self):
        def namespace_app(root):
            directory = root / "apps/gcp/scoped-policy"
            directory.mkdir()
            (root / APP / "extra.yaml").rename(directory / "policy.yaml")
            (directory / "kustomization.yaml").write_text(json.dumps({
                "resources": ["policy.yaml"], "namespace": "apps"}))
            file = root / APP / "kustomization.yaml"
            config = yaml_object(file)
            config["resources"].remove("extra.yaml")
            file.write_text(json.dumps(config))
            (root / "apps/gcp/kustomization.yaml").write_text(json.dumps({
                "resources": ["ci-dashboard", "scoped-policy"]}))

        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for target_kind, name, namespace in (
                ("Gateway", "eg-internal", "infra"),
                ("HTTPRoute", "ci-dashboard-key-read", "apps"),
                ("HTTPRoute", "ci-dashboard-key-pages", "apps"),
            ):
                for singular, effective_namespace in ((False, False), (True, False), (False, True)):
                    metadata = {"name": "inherited"}
                    if not effective_namespace:
                        metadata["namespace"] = namespace
                    ref = {"kind": target_kind, "name": name}
                    spec = {"targetRef": ref} if singular else {"targetRefs": [ref]}
                    with self.subTest(kind=kind, target=name, singular=singular, effective=effective_namespace):
                        result = self.check(extra={"kind": kind, "metadata": metadata, "spec": spec},
                            prepare=namespace_app if effective_namespace and target_kind == "HTTPRoute" else None)
                        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("must not inherit", result.stderr)

    def test_route_and_gateway_selector_policies(self):
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for filename in ("api-key-read-route.yaml", "api-key-pages-route.yaml"):
                with self.subTest(kind=kind, route=filename):
                    result = self.check(filename, lambda d: d["metadata"].update(labels={"test": "selected"}),
                        extra={"kind": kind, "metadata": {"name": "selector", "namespace": "apps"},
                               "spec": {"targetSelectors": [{"kind": "HTTPRoute", "matchLabels": {"test": "selected"}}]}})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("must not inherit a selector policy", result.stderr)
            for control in ("unmatched", "kustomize-label", "flux-label", "tracking-label"):
                def prepare(root):
                    if control == "kustomize-label":
                        file = root / GATEWAY / "kustomization.yaml"
                        config = yaml_object(file)
                        config["commonLabels"] = {"test-gateway": "selected"}
                        file.write_text(json.dumps(config))
                    if control == "flux-label":
                        file = root / "infrastructure/gcp/gateways/gateway-config.yaml"
                        config = yaml_object(file)
                        config["spec"]["commonMetadata"] = {"labels": {"test-gateway": "selected"}}
                        file.write_text(json.dumps(config))
                labels = ({"kustomize.toolkit.fluxcd.io/name": "gateway-config"}
                          if control == "tracking-label" else {"test-gateway": "selected"})
                with self.subTest(kind=kind, control=control):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "selector"},
                        "spec": {"targetSelectors": [{"kind": "Gateway", "matchLabels": labels}]}}, prepare=prepare)
                    self.assertEqual(result.returncode, int(control != "unmatched"), result.stdout + result.stderr)

    def test_conjunctive_label_expressions(self):
        tracking = "kustomize.toolkit.fluxcd.io/name"
        absent = "fixture.example/absent"
        cases = [
            (absent, "Exists", [], False), (absent, "DoesNotExist", [], True),
            (tracking, "In", ["gateway-config"], True), (tracking, "In", ["other"], False),
            (absent, "In", ["anything"], False), (tracking, "NotIn", ["gateway-config"], False),
            (tracking, "NotIn", ["other"], True), (absent, "NotIn", ["anything"], True),
        ]
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for key, operator, values, matching in cases:
                with self.subTest(kind=kind, key=key, operator=operator, values=values):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "expression"},
                        "spec": {"targetSelectors": [{"kind": "Gateway",
                            "matchLabels": {tracking: "gateway-config"},
                            "matchExpressions": [{"key": key, "operator": operator, "values": values},
                                                 {"key": tracking, "operator": "Exists"}]}]}})
                    self.assertEqual(result.returncode, int(matching), result.stdout + result.stderr)

    def test_cross_namespace_selector_requires_matching_grant(self):
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for target_kind in ("Gateway", "HTTPRoute"):
                for control in ("no-grant", "wrong-name", "matching", "no-label-match"):
                    def prepare(root):
                        gateway = target_kind == "Gateway"
                        policy_namespace, target_namespace = ("apps", "infra") if gateway else ("infra", "apps")
                        target_name = "eg-internal" if gateway else "ci-dashboard-key-read"
                        policy_scope, grant_scope = (Path("apps/gcp"), GATEWAY) if gateway else (GATEWAY, Path("apps/gcp"))
                        register_fixture(root, policy_scope, "cross-policy.yaml", {
                            "apiVersion": "gateway.envoyproxy.io/v1alpha1", "kind": kind,
                            "metadata": {"name": "cross-policy", "namespace": policy_namespace},
                            "spec": {"targetSelectors": [{"kind": target_kind, "namespaces": {"from": "All"},
                                "matchLabels": {"kustomize.toolkit.fluxcd.io/name":
                                    "unrelated" if control == "no-label-match" else ("gateway-config" if gateway else "apps")}}]}})
                        if control != "no-grant":
                            register_fixture(root, grant_scope, "grant.yaml", {
                                "apiVersion": "gateway.networking.k8s.io/v1beta1", "kind": "ReferenceGrant",
                                "metadata": {"name": "grant", "namespace": target_namespace},
                                "spec": {"from": [{"group": "gateway.envoyproxy.io", "kind": kind,
                                                   "namespace": policy_namespace}],
                                         "to": [{"group": "gateway.networking.k8s.io", "kind": target_kind,
                                                 "name": "unrelated" if control == "wrong-name" else target_name}]}})
                    with self.subTest(kind=kind, target=target_kind, control=control):
                        result = self.check(prepare=prepare)
                        self.assertEqual(result.returncode, int(control == "matching"), result.stdout + result.stderr)

    def test_listener_sections_and_unsupported_selectors(self):
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for section, matching in (("gke-backend-https", True),
                                      ("wildcard-pingcap-net-http", False),
                                      ("wildcard-pingcap-net-https", True)):
                with self.subTest(kind=kind, section=section):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "listener"},
                        "spec": {"targetRefs": [{"kind": "Gateway", "name": "eg-internal", "sectionName": section}]}})
                    self.assertEqual(result.returncode, int(matching), result.stdout + result.stderr)
        for selector in (
            {"kind": "Gateway", "namespaces": {"from": "Selector", "selector": {"matchLabels": {"team": "operations"}}}},
            {"kind": "Gateway", "matchExpressions": [{"key": "team", "operator": "Unsupported"}]},
        ):
            with self.subTest(selector=selector):
                result = self.check(extra={"kind": "SecurityPolicy", "metadata": {"name": "unsupported"},
                    "spec": {"targetSelectors": [selector]}})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("review required:", result.stderr)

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
