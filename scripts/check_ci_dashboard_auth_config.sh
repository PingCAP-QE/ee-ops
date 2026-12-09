#!/usr/bin/env bash
# Static Dashboard Google/API-key contract check. Requires Python 3, yq v4, Flux.
set -euo pipefail
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python3 - "$repo_root" <<'PY'
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(sys.argv[1]) / "apps/gcp/ci-dashboard"

def load(name):
    # --tojson also supports the yq 4.6 version installed by CI.
    return json.loads(subprocess.check_output(
        ["yq", "eval", "--tojson", ".", str(root / name)], text=True,
    ))

def require(condition, message):
    if not condition:
        raise SystemExit("FAIL: " + message)

resources = load("kustomization.yaml").get("resources", [])
for name in ("release.yaml", "security-policy.yaml", "external-secret.yaml",
             "api-clients-secret.yaml", "machine-api-route.yaml", "machine-flaky-pages-route.yaml"):
    require(name in resources, "kustomization.yaml must include " + name)

release = load("release.yaml")
policy = load("security-policy.yaml")["spec"]
external = load("external-secret.yaml")
require(external["metadata"].get("namespace") == "apps"
        and external["spec"].get("target", {}).get("name") == "ci-dashboard-oidc",
        "retain the apps/ci-dashboard-oidc Secret target")
require(external["spec"].get("secretStoreRef") == {
    "name": "ee-gcp-sm", "kind": "ClusterSecretStore",
}, "retain the existing GCP Secret Manager store")
extracts = external["spec"].get("dataFrom", [])
require(len(extracts) == 1 and extracts[0].get("extract", {}).get("key")
        == "google-oauth2-client-ee-apps", "retain the existing OIDC credential source")
env = release["spec"]["values"]["env"]

def one_env(name):
    matches = [item for item in env if item.get("name") == name]
    require(len(matches) == 1, "expected one " + name)
    return matches[0]

client = one_env("CI_DASHBOARD_OIDC_CLIENT_ID")
require("value" not in client and client.get("valueFrom") == {
    "secretKeyRef": {"name": "ci-dashboard-oidc", "key": "client-id"},
}, "app must reference ci-dashboard-oidc/client-id, without a literal or optional value")
domains = one_env("CI_DASHBOARD_OIDC_HOSTED_DOMAINS")
require(domains.get("value") == "pingcap.com" and "valueFrom" not in domains,
        "Workspace domain must match the approved pingcap.com policy")
require(not any(item.get("name") == "CI_DASHBOARD_AUTH_DISABLED" for item in env),
        "production must not set the development authentication bypass")
oidc = policy["oidc"]
require(oidc.get("provider", {}).get("issuer") == "https://accounts.google.com",
        "retain the Google OIDC issuer")
require(oidc.get("clientIDRef", {}).get("name") == "ci-dashboard-oidc"
        and oidc.get("clientSecret", {}).get("name") == "ci-dashboard-oidc",
        "gateway and app must use the existing OIDC client")
require(oidc.get("redirectURL") == "https://%REQ(:authority)%/dashboard/oauth2/callback",
        "use the request authority for the Dashboard OIDC callback")
require(oidc.get("forwardIDToken") == {"header": "X-CI-Dashboard-ID-Token"},
        "forward the Google ID token in the backend's exact header")
require(oidc.get("disableTokenEncryption", False) is False,
        "do not disable OIDC session token encryption")
require(sorted(oidc.get("scopes", [])) == ["email", "openid", "profile"],
        "retain openid/email/profile scopes")
require(policy.get("csrf") == {}, "retain enforcing CSRF without extra origins")
require("jwt" not in policy and "passThroughAuthHeader" not in oidc,
        "Dashboard browser policy must stay OIDC-only without passThroughAuthHeader")
require(policy.get("targetRefs") == [
    {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}
    for name in ("ci-dashboard", "ci-dashboard-flaky-read")
], "retain only the two existing browser policy targets")

api_env = one_env("CI_DASHBOARD_API_CLIENTS_JSON")
require(api_env == {"name": "CI_DASHBOARD_API_CLIENTS_JSON", "valueFrom": {
    "secretKeyRef": {"name": "ci-dashboard-api-clients", "key": "clients.json"},
}}, "API config must use the required ci-dashboard-api-clients/clients.json reference")
api_external = load("api-clients-secret.yaml")
require(api_external.get("apiVersion") == "external-secrets.io/v1"
        and api_external.get("kind") == "ExternalSecret"
        and api_external.get("metadata", {}).get("name") == "ci-dashboard-api-clients"
        and api_external.get("metadata", {}).get("namespace") == "apps",
        "API clients must have a separate apps ExternalSecret")
require(api_external.get("spec") == {
    "refreshInterval": "1h",
    "secretStoreRef": {"name": "ee-gcp-sm", "kind": "ClusterSecretStore"},
    "target": {"name": "ci-dashboard-api-clients", "creationPolicy": "Owner"},
    "dataFrom": [{"extract": {"key": "ci-dashboard-api-clients"}}],
}, "API config must sync only the dedicated hash configuration, not OAuth/raw keys")

# Complete Flaky data is a finite contract, not a prefix or a parameter template.
paths = ["/api/v1/flaky/" + name for name in (
    "trend", "composition", "distinct-case-counts", "case-flow-v2",
    "issue-weekly-rates", "top-cases", "top-jobs", "period-comparison",
)] + ["/api/v1/pages/flaky"] + ["/api/v1/pages/flaky/" + name for name in (
    "distinct_flaky_case_counts", "issue_sections", "issue_case_rates",
    "chart_sections", "top_jobs", "failure_category_share",
    "failure_category_trend", "period_comparison",
)]
# HTTPRoute's CRD limit is 16 rules; preserve the 17-path contract as 8 + 9.
routes = {}
for filename, name, route_paths in (
    ("machine-api-route.yaml", "ci-dashboard-machine-api", paths[:8]),
    ("machine-flaky-pages-route.yaml", "ci-dashboard-machine-flaky-pages", paths[8:]),
):
    route = load(filename)
    routes[name] = route
    require(route.get("apiVersion") == "gateway.networking.k8s.io/v1"
            and route.get("kind") == "HTTPRoute"
            and route.get("metadata", {}).get("name") == name
            and route.get("metadata", {}).get("namespace") == "apps",
            "retain the dedicated apps/" + name + " HTTPRoute")
    require(route["metadata"].get("annotations", {}).get("authz.pingcap.net/exempt") ==
            "backend independently verifies per-client API keys and exact GET permissions; no anonymous application access"
            and "authz.pingcap.net/pending" not in route["metadata"].get("annotations", {}),
            "machine route must declare the reviewed backend authentication boundary: " + name)
    require(route.get("spec") == {
        "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
        "hostnames": ["prow.tidb.net"],
        "rules": [{
            "matches": [{"method": "GET", "path": {
                "type": "Exact", "value": path.replace("/api/v1/", "/dashboard-api/v1/", 1),
            }}],
            "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                "type": "ReplaceFullPath", "replaceFullPath": path,
            }}}],
            "backendRefs": [{"name": "ci-dashboard", "port": 80}],
        } for path in route_paths],
    }, "machine route must contain only its approved Exact GET rewrites/backend, no retries: " + name)

# Env is app-only; a future job env/envFrom must not receive the server config.
def contains_api_config(value):
    if isinstance(value, dict):
        return (value.get("name") in ("CI_DASHBOARD_API_CLIENTS_JSON", "ci-dashboard-api-clients")
                or any(contains_api_config(item) for item in value.values()))
    return isinstance(value, list) and any(contains_api_config(item) for item in value)

for file in root.glob("*.yaml"):
    if file.name in ("release.yaml", "api-clients-secret.yaml", "kustomization.yaml"):
        continue
    documents = subprocess.check_output(
        ["yq", "eval-all", "--tojson", "-I=0", "--no-doc", ".", str(file)], text=True,
    )
    require(not any(contains_api_config(json.loads(line)) for line in documents.splitlines()),
            "API clients config is app-only; unexpected reference in " + file.name)

# Render only the two existing scopes, using native offline Flux for effective
# namespaces, commonMetadata and ownership labels. No kubeconfig/cluster lookup.
# Unregistered PoC manifests are not effective attachments.
repo = root.parents[2]
objects = []
for flux_file, expected_path in (
    ("clusters/gcp/02-apps.yaml", "apps/gcp"),
    ("infrastructure/gcp/gateways/gateway-config.yaml", "infrastructure/gcp/gateways/config"),
):
    definition = load(repo / flux_file)
    flux = definition["spec"]
    require(flux.get("path", "").removeprefix("./") == expected_path,
            "review Dashboard policy scope if Flux path changes: " + flux_file)
    require(not flux.get("postBuild"), "review new Flux postBuild transforms: " + flux_file)
    with tempfile.TemporaryDirectory() as temporary:
        # Flux dry-run edits its input Kustomization and .original backup. Never use the checkout.
        render_root = Path(temporary) / "source"
        shutil.copytree(repo / expected_path, render_root, copy_function=shutil.copyfile)
        render_root.chmod(0o700)
        rendered = subprocess.check_output([
            "flux", "build", "kustomization", definition["metadata"]["name"],
            "--dry-run", "--path", str(render_root),
            "--kustomization-file", str(repo / flux_file),
            "--namespace", definition["metadata"].get("namespace", "flux-system"),
            "--kubeconfig", "/dev/null", "--cache-dir", temporary,
        ], text=True, env={**os.environ, "HOME": temporary, "KUBECONFIG": "/dev/null"})
    documents = subprocess.check_output(
        ["yq", "eval-all", "--tojson", "-I=0", "--no-doc", "select(.kind != null)", "-"],
        input=rendered, text=True,
    )
    objects.extend(json.loads(line) for line in documents.splitlines())

protected = []
for kind, namespace, name in [("Gateway", "infra", "eg-internal")] + [
    ("HTTPRoute", "apps", name) for name in routes
]:
    matches = [obj for obj in objects if obj.get("kind") == kind
               and obj.get("metadata", {}).get("namespace", "default") == namespace
               and obj["metadata"].get("name") == name]
    require(len(matches) == 1, "expected one effective " + namespace + "/" + name)
    protected.append(matches[0])
    if kind == "HTTPRoute":
        require(matches[0]["spec"] == routes[name]["spec"],
                "effective machine route must retain its exact GET contract: " + name)

# The machine routes have literal hostnames and a fixed Gateway parent. Only
# listeners capable of serving them can inherit a listener-scoped policy.
gateway = protected[0]
listeners = set()
for route in protected[1:]:
    for parent in route["spec"]["parentRefs"]:
        if (parent["name"], parent.get("namespace", route["metadata"]["namespace"])) != (
                gateway["metadata"]["name"], gateway["metadata"]["namespace"]):
            continue
        for listener in gateway["spec"]["listeners"]:
            hostname = listener.get("hostname")
            if (listener["protocol"] not in ("HTTP", "HTTPS")
                    or (parent.get("sectionName") and parent["sectionName"] != listener["name"])
                    or (parent.get("port") and parent["port"] != listener["port"])
                    or not any(not hostname or hostname == host or (
                        hostname.startswith("*.") and host.endswith(hostname[1:]))
                        for host in route["spec"]["hostnames"])):
                continue
            allowed = listener.get("allowedRoutes", {})
            if allowed.get("kinds") and not any(kind.get("kind") == "HTTPRoute"
                    and kind.get("group", "gateway.networking.k8s.io") == "gateway.networking.k8s.io"
                    for kind in allowed["kinds"]):
                continue
            scope = allowed.get("namespaces", {}).get("from", "Same")
            require(scope in ("Same", "All"), "review required: listener namespace selector")
            if scope == "All" or gateway["metadata"]["namespace"] == route["metadata"]["namespace"]:
                listeners.add(listener["name"])
require(listeners, "effective Gateway must have a listener serving the machine routes")

def labels_match(selector, labels):
    matches = all(labels.get(key) == value for key, value in selector.get("matchLabels", {}).items())
    for expression in selector.get("matchExpressions", []):
        key, operator = expression["key"], expression["operator"]
        values = expression.get("values", [])
        require(operator in ("In", "NotIn", "Exists", "DoesNotExist")
                and (bool(values) if operator in ("In", "NotIn") else not values),
                "review required: unsupported label expression")
        matches = matches and {
            "In": key in labels and labels[key] in values,
            "NotIn": key not in labels or labels[key] not in values,
            "Exists": key in labels,
            "DoesNotExist": key not in labels,
        }[operator]
    return matches

def granted(policy, target):
    # Only these two policy kinds -> protected Gateway/HTTPRoute references.
    return any(grant.get("kind") == "ReferenceGrant"
        and grant.get("apiVersion", "").startswith("gateway.networking.k8s.io/")
        and grant["metadata"].get("namespace", "default") == target["metadata"]["namespace"]
        and any(ref.get("group") == "gateway.envoyproxy.io" and ref.get("kind") == policy["kind"]
                and ref.get("namespace") == policy["metadata"].get("namespace", "default")
                for ref in grant["spec"].get("from", []))
        and any(ref.get("group") == "gateway.networking.k8s.io" and ref.get("kind") == target["kind"]
                and ref.get("name", target["metadata"]["name"]) == target["metadata"]["name"]
                for ref in grant["spec"].get("to", [])) for grant in objects)

for obj in objects:
    if (obj.get("kind") not in ("SecurityPolicy", "BackendTrafficPolicy")
            or not obj.get("apiVersion", "").startswith("gateway.envoyproxy.io/")):
        continue
    namespace = obj.get("metadata", {}).get("namespace", "default")
    spec = obj.get("spec", {})
    refs = spec.get("targetRefs", []) + ([spec["targetRef"]] if "targetRef" in spec else [])
    for target in protected:
        same_namespace = target["metadata"]["namespace"] == namespace
        for ref in refs:
            if (not same_namespace or ref.get("group", "gateway.networking.k8s.io") != "gateway.networking.k8s.io"
                    or ref.get("kind") != target["kind"] or ref.get("name") != target["metadata"]["name"]):
                continue
            section = ref.get("sectionName")
            attaches = (not section or (section in listeners if target["kind"] == "Gateway" else
                        any(rule.get("name") == section for rule in target["spec"]["rules"])))
            require(not attaches, "machine route must not inherit SecurityPolicy/BackendTrafficPolicy: "
                    + obj["metadata"]["name"])
        for selector in spec.get("targetSelectors", []):
            if (selector.get("group", "gateway.networking.k8s.io") != "gateway.networking.k8s.io"
                    or selector.get("kind") != target["kind"]
                    or not labels_match(selector, target["metadata"].get("labels", {}))):
                continue
            scope = selector.get("namespaces", {}).get("from", "Same")
            if (scope == "Same" and not same_namespace) or (not same_namespace and not granted(obj, target)):
                continue
            require(scope in ("Same", "All"), "review required: policy namespace selector")
            require(False, "machine route must not inherit a selector policy: " + obj["metadata"]["name"])
print("PASS: Dashboard Google identity and 17-path backend API-key configuration agree (static only)")
PY
