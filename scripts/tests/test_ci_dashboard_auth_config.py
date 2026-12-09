"""Mutation tests for the Dashboard's static authentication trust boundary."""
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


def register_fixture(root, directory, name, obj):
    file = root / directory / "kustomization.yaml"
    config = yaml_object(file)
    config["resources"].append(name)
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

    def check(self, filename=None, mutate=None, extra=None, prepare=None, verify=None):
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
            if extra:
                extra = copy.deepcopy(extra)
                extra.setdefault("apiVersion", "gateway.envoyproxy.io/v1alpha1")
                spec = extra.get("spec", {})
                targets = spec.get("targetRefs", []) + spec.get("targetSelectors", [])
                if "targetRef" in spec:
                    targets.append(spec["targetRef"])
                gateway_policy = any(target.get("kind") == "Gateway" for target in targets)
                directory = GATEWAY if gateway_policy else APP
                (root / directory / "extra.yaml").write_text(json.dumps(extra))
                if gateway_policy:
                    # A no-namespace Gateway policy inherits Flux targetNamespace=infra.
                    with (root / GATEWAY / "kustomization.yaml").open("a") as handle:
                        handle.write("\n  - extra.yaml\n")
                else:
                    documents["kustomization.yaml"][0]["resources"].append("extra.yaml")
            for name, objects in documents.items():
                (root / APP / name).write_text("\n---\n".join(map(json.dumps, objects)))
            if prepare:
                prepare(root)
            result = subprocess.run(["bash", str(root / GUARD)], capture_output=True, text=True)
            if verify:
                verify(root)
            return result

    def test_baseline(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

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
                        # Restore only this test's fixture permissions for reliable cleanup.
                        for path in root.rglob("*"):
                            path.chmod(0o700 if path.is_dir() else 0o600)

                result = self.check(prepare=prepare, verify=verify)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unsafe_mutations_rejected(self):
        route = "machine-api-route.yaml"
        secret = "api-clients-secret.yaml"
        release = "release.yaml"
        policy = "security-policy.yaml"
        cases = [
            (route, "prefix", lambda d: d["spec"]["rules"][0]["matches"][0]["path"].update(type="PathPrefix")),
            (route, "HEAD", lambda d: d["spec"]["rules"][0]["matches"][0].update(method="HEAD")),
            (route, "methodless", lambda d: d["spec"]["rules"][0]["matches"][0].pop("method")),
            (route, "omitted endpoint", lambda d: d["spec"]["rules"].pop()),
            (route, "extra endpoint", lambda d: d["spec"]["rules"].append(copy.deepcopy(d["spec"]["rules"][0]))),
            (route, "wrong rewrite", lambda d: d["spec"]["rules"][0]["filters"][0]["urlRewrite"]["path"].update(replaceFullPath="/api/v1/utilization")),
            (route, "retry", lambda d: d["spec"]["rules"][0].update(retry={"attempts": 1})),
            (route, "extra host", lambda d: d["spec"]["hostnames"].append("prow.pingcap.net")),
            (route, "wrong gateway", lambda d: d["spec"]["parentRefs"][0].update(name="other")),
            (route, "wrong backend", lambda d: d["spec"]["rules"][0]["backendRefs"][0].update(name="other")),
            (route, "no exemption", lambda d: d["metadata"].pop("annotations")),
            (route, "pending", lambda d: d["metadata"]["annotations"].update({"authz.pingcap.net/pending": "later"})),
            (secret, "wrong store", lambda d: d["spec"]["secretStoreRef"].update(name="other")),
            (secret, "OAuth source", lambda d: d["spec"]["dataFrom"][0]["extract"].update(key="google-oauth2-client-ee-apps")),
            (secret, "wrong projection", lambda d: d["spec"]["target"].update(name="wrong")),
            (release, "optional config", lambda d: next(e for e in d["spec"]["values"]["env"] if e["name"] == "CI_DASHBOARD_API_CLIENTS_JSON")["valueFrom"]["secretKeyRef"].update(optional=True)),
            (release, "literal config", lambda d: next(e for e in d["spec"]["values"]["env"] if e["name"] == "CI_DASHBOARD_API_CLIENTS_JSON").update(value="[]")),
            (release, "dev bypass", lambda d: d["spec"]["values"]["env"].append({"name": "CI_DASHBOARD_AUTH_DISABLED", "value": "true"})),
            (policy, "wrong ID token header", lambda d: d["spec"]["oidc"]["forwardIDToken"].update(header="X-Email")),
            (policy, "passThrough", lambda d: d["spec"]["oidc"].update(passThroughAuthHeader=True)),
            (policy, "JWT browser", lambda d: d["spec"].update(jwt={"optional": True})),
            (policy, "machine OIDC attachment", lambda d: d["spec"]["targetRefs"].append({"kind": "HTTPRoute", "name": "ci-dashboard-machine-api"})),
            ("kustomization.yaml", "unregistered route", lambda d: d["resources"].remove(route)),
            ("kustomization.yaml", "unregistered Secret", lambda d: d["resources"].remove(secret)),
            ("kustomization.yaml", "unregistered page route", lambda d: d["resources"].remove("machine-flaky-pages-route.yaml")),
        ]
        # Reuse every route mutation on the page route; no duplicate path fixture.
        cases += [("machine-flaky-pages-route.yaml", label, mutate)
                  for filename, label, mutate in cases if filename == route]
        for filename, label, mutate in cases:
            with self.subTest(filename=filename, label=label):
                result = self.check(filename, mutate)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("FAIL:", result.stderr)

    def test_route_selector_policies_rejected(self):
        for filename in ("machine-api-route.yaml", "machine-flaky-pages-route.yaml"):
            for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
                with self.subTest(filename=filename, kind=kind):
                    result = self.check(filename,
                        lambda d: d["metadata"].update(labels={"test": "selected"}),
                        extra={"kind": kind, "metadata": {"name": "unsafe", "namespace": "apps"},
                               "spec": {"targetSelectors": [{"kind": "HTTPRoute", "matchLabels": {"test": "selected"}}]}})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("must not inherit a selector policy", result.stderr)

    def test_effective_namespace_policies_rejected(self):
        def namespace_app(root):
            # Like dl/app, scope the namespace to this policy, not cross-namespace RBAC.
            directory = root / "apps/gcp/scoped-policy"
            directory.mkdir()
            (root / APP / "extra.yaml").rename(directory / "policy.yaml")
            (directory / "kustomization.yaml").write_text(json.dumps({
                "resources": ["policy.yaml"], "namespace": "apps",
            }))
            file = root / APP / "kustomization.yaml"
            config = json.loads(file.read_text())
            config["resources"].remove("extra.yaml")
            file.write_text(json.dumps(config))
            file = root / "apps/gcp/kustomization.yaml"
            file.write_text(json.dumps({"resources": ["ci-dashboard", "scoped-policy"]}))

        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for target_kind, name, prepare in (
                ("Gateway", "eg-internal", None),  # Flux targetNamespace=infra
                ("HTTPRoute", "ci-dashboard-machine-api", namespace_app),
                ("HTTPRoute", "ci-dashboard-machine-flaky-pages", namespace_app),
            ):
                with self.subTest(kind=kind, target=name):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "inherited"},
                        "spec": {"targetRefs": [{"kind": target_kind, "name": name}]}}, prepare=prepare)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("must not inherit", result.stderr)

    def test_gateway_selector_uses_effective_labels(self):
        def label_gateway_scope(root):
            with (root / GATEWAY / "kustomization.yaml").open("a") as handle:
                handle.write("\ncommonLabels:\n  test-gateway: selected\n")

        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for matching in (False, True):
                with self.subTest(kind=kind, matching=matching):
                    result = self.check(extra={"kind": kind,
                        "metadata": {"name": "selector", "namespace": "infra"},
                        "spec": {"targetSelectors": [{"group": "gateway.networking.k8s.io",
                            "kind": "Gateway", "matchLabels": {"test-gateway": "selected"}}]}},
                        prepare=label_gateway_scope if matching else None)
                    self.assertEqual(result.returncode, 1 if matching else 0, result.stdout + result.stderr)
                    if matching:
                        self.assertIn("must not inherit a selector policy", result.stderr)

    def test_native_flux_labels_reject_matching_policies(self):
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for label, value in (("kustomize.toolkit.fluxcd.io/name", "gateway-config"),
                                 ("fixture.example/team", "operations")):
                def prepare(root):
                    if label == "fixture.example/team":
                        file = root / "infrastructure/gcp/gateways/gateway-config.yaml"
                        definition = yaml_object(file)
                        definition["spec"]["commonMetadata"] = {"labels": {label: value}}
                        file.write_text(json.dumps(definition))
                with self.subTest(kind=kind, label=label):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "native-label"},
                        "spec": {"targetSelectors": [{"kind": "Gateway", "matchLabels": {label: value}}]}},
                        prepare=prepare)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("must not inherit a selector policy", result.stderr)

    def test_conjunctive_label_expressions(self):
        tracking = "kustomize.toolkit.fluxcd.io/name"
        absent = "fixture.example/absent"
        cases = [
            (absent, "Exists", [], False),
            (absent, "DoesNotExist", [], True),
            (tracking, "In", ["gateway-config"], True),
            (tracking, "In", ["other"], False),
            (absent, "In", ["anything"], False),
            (tracking, "NotIn", ["gateway-config"], False),
            (tracking, "NotIn", ["other"], True),
            (absent, "NotIn", ["anything"], True),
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
                        target_name = "eg-internal" if gateway else "ci-dashboard-machine-api"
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

    def test_gateway_listener_sections(self):
        for kind in ("SecurityPolicy", "BackendTrafficPolicy"):
            for section, matching in (("wildcard-pingcap-net-http", True),
                                      ("wildcard-pingcap-net-https", False)):
                with self.subTest(kind=kind, section=section):
                    result = self.check(extra={"kind": kind, "metadata": {"name": "listener"},
                        "spec": {"targetRefs": [{"kind": "Gateway", "name": "eg-internal", "sectionName": section}]}})
                    self.assertEqual(result.returncode, int(matching), result.stdout + result.stderr)

    def test_unsupported_namespace_selector_requires_review(self):
        result = self.check(extra={"kind": "SecurityPolicy", "metadata": {"name": "namespace-selector"},
            "spec": {"targetSelectors": [{"kind": "Gateway", "namespaces": {
                "from": "Selector", "selector": {"matchLabels": {"team": "operations"}}}}]}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("review required: policy namespace selector", result.stderr)

    def test_external_policy_and_job_references_rejected(self):
        for kind, target_kind, namespace, name in [
            ("SecurityPolicy", "HTTPRoute", "apps", "ci-dashboard-machine-api"),
            ("BackendTrafficPolicy", "HTTPRoute", "apps", "ci-dashboard-machine-api"),
            ("SecurityPolicy", "HTTPRoute", "apps", "ci-dashboard-machine-flaky-pages"),
            ("BackendTrafficPolicy", "HTTPRoute", "apps", "ci-dashboard-machine-flaky-pages"),
            ("SecurityPolicy", "Gateway", "infra", "eg-internal"),
            ("BackendTrafficPolicy", "Gateway", "infra", "eg-internal"),
        ]:
            with self.subTest(kind=kind, target=target_kind, name=name):
                result = self.check(extra={"kind": kind, "metadata": {"name": "unsafe", "namespace": namespace},
                                           "spec": {"targetRefs": [{"kind": target_kind, "name": name}]}})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("must not inherit", result.stderr)
        for reference in [
            {"env": [{"name": "CI_DASHBOARD_API_CLIENTS_JSON", "value": "[]"}]},
            {"envFrom": [{"secretRef": {"name": "ci-dashboard-api-clients"}}]},
        ]:
            with self.subTest(reference=reference):
                result = self.check(extra={"kind": "Deployment", "spec": reference})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("app-only", result.stderr)


if __name__ == "__main__":
    unittest.main()
