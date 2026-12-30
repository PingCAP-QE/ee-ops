#!/usr/bin/env bash
# Same-URL API-key routes plus app-only hash Secret env; preserve browser OIDC.
# Static source/native Flux contract. Requires Python 3, yq v4 and Flux.
set -euo pipefail
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python3 - "$repo_root" <<'PY'
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(sys.argv[1]) / "apps/gcp/ci-dashboard"

def load(name, expression="."):
    # --tojson also supports the yq 4.6 version installed by CI.
    return json.loads(subprocess.check_output(
        ["yq", "eval", "--tojson", expression, str(root / name)], text=True,
    ))

def require(condition, message):
    if not condition:
        raise SystemExit("FAIL: " + message)

resources = load("kustomization.yaml").get("resources", [])
for name in ("release.yaml", "security-policy.yaml", "external-secret.yaml",
             "flaky-read-route.yaml", "api-clients-secret.yaml",
             "api-key-read-route.yaml", "api-key-pages-route.yaml", "api-key-policy.yaml"):
    require(name in resources, "kustomization.yaml must include " + name)

cookie_filters = [
    {"type": "RequestHeaderModifier", "requestHeaderModifier": {"remove": ["Cookie"]}},
    {"type": "ResponseHeaderModifier", "responseHeaderModifier": {"remove": ["Set-Cookie"]}},
]
# Machine requests must not forward a caller-supplied Google identity token.
machine_filters = [
    {"type": "RequestHeaderModifier", "requestHeaderModifier": {
        "remove": ["Cookie", "X-CI-Dashboard-ID-Token"]}},
    cookie_filters[1],
]
release = load("release.yaml")
require("postRenderers" not in release["spec"], "review any Dashboard Helm postRenderers addition")
require(release["spec"]["values"].get("httpRoute") == {
    "enabled": True,
    "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
    "hostnames": ["prow.pingcap.net"],
    "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/dashboard/"}}],
               "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                   "type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}}}, *cookie_filters]}],
}, "retain the enabled primary browser route and its exact hosts/parent/rewrite")
flaky = load("flaky-read-route.yaml", 'select(.kind == "HTTPRoute")')
require(flaky["spec"] == {
    "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
    "hostnames": ["prow.pingcap.net"],
    "rules": [{"matches": [{"method": "GET", "path": {"type": "Exact", "value":
                   path.replace("/api/v1/", "/dashboard/api/v1/", 1)}}],
               "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                   "type": "ReplaceFullPath", "replaceFullPath": path}}}, *cookie_filters],
               "backendRefs": [{"name": "ci-dashboard", "port": 80}],
               "timeouts": {"request": "15s"}}
              for path in ("/api/v1/flaky/top-cases", "/api/v1/pages/flaky/period_comparison",
                           "/api/v1/pages/flaky/issue_case_rates")],
}, "retain the existing flaky browser GET/rewrite/timeout contract")
routes = {}
# Require both hosts until existing API-key clients complete the domain migration.
for filename, name, paths in (
    ("api-key-read-route.yaml", "ci-dashboard-key-read", (
        "/api/v1/flaky/trend", "/api/v1/flaky/composition",
        "/api/v1/flaky/distinct-case-counts", "/api/v1/flaky/case-flow-v2",
        "/api/v1/flaky/issue-weekly-rates", "/api/v1/flaky/top-cases",
        "/api/v1/flaky/top-jobs", "/api/v1/flaky/period-comparison")),
    ("api-key-pages-route.yaml", "ci-dashboard-key-pages", (
        "/api/v1/pages/flaky", "/api/v1/pages/flaky/distinct_flaky_case_counts",
        "/api/v1/pages/flaky/issue_sections", "/api/v1/pages/flaky/issue_case_rates",
        "/api/v1/pages/flaky/chart_sections", "/api/v1/pages/flaky/top_jobs",
        "/api/v1/pages/flaky/failure_category_share", "/api/v1/pages/flaky/failure_category_trend",
        "/api/v1/pages/flaky/period_comparison")),
):
    route = load(filename)
    require(route.get("apiVersion") == "gateway.networking.k8s.io/v1"
            and route.get("kind") == "HTTPRoute"
            and route.get("metadata", {}).get("name") == name
            and route["metadata"].get("namespace") == "apps",
            "retain the exact API-key route identity: " + filename)
    require(not route["metadata"].get("annotations"), "no API-key policy exemption: " + name)
    require(route["spec"] == {
        "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
        "hostnames": ["prow.pingcap.net"],
        "rules": [{"matches": [{"method": "GET", "path": {
                       "type": "Exact", "value": "/dashboard" + path},
                       "headers": [{"name": "X-CI-Dashboard-API-Key",
                                    "type": "RegularExpression", "value": ".*"}]}],
                   "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                       "type": "ReplaceFullPath", "replaceFullPath": path}}}, *machine_filters],
                   "backendRefs": [{"name": "ci-dashboard", "port": 80}]}
                  for path in paths],
    }, "retain the exact same-URL API-key GET/header/rewrite contract: " + name)
    routes[name] = route

policy = load("security-policy.yaml")["spec"]
external = load("external-secret.yaml")
require(external["metadata"].get("namespace") == "apps"
        and external["spec"].get("target", {}).get("name") == "ci-dashboard-oidc",
        "retain the apps/ci-dashboard-oidc Secret target")
require(external["spec"].get("secretStoreRef") == {
    "name": "ee-gcp-sm-apps", "kind": "ClusterSecretStore",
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
jwt = policy.get("jwt", {})
require("passThroughAuthHeader" not in oidc and jwt.get("optional") is False
        and jwt.get("failOpen", False) is False,
        "Dashboard must require OIDC login and validation of the forwarded ID token")
providers = jwt.get("providers", [])
require(len(providers) == 1, "Dashboard requires exactly one JWT provider")
provider = providers[0]
require(provider.get("issuer") == oidc["provider"]["issuer"]
        and provider.get("extractFrom") == {"headers": [{"name": oidc["forwardIDToken"]["header"]}]},
        "Dashboard must validate the Google ID token sent to the backend")
authorization = policy.get("authorization", {})
rules = authorization.get("rules", [])
require(authorization.get("defaultAction") == "Deny" and len(rules) == 1,
        "Dashboard must deny by default and have a single read grant")
grant = rules[0]
require(grant.get("action") == "Allow" and grant.get("operation") == {"methods": ["GET", "HEAD"]}
        and grant.get("principal") == {"jwt": {
            "provider": provider["name"], "claims": [{"name": "hd", "values": ["pingcap.com"]}],
        }}, "Dashboard only allows reads by verified pingcap.com Workspace users")
require(policy.get("targetRefs") == [
    {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}
    for name in ("ci-dashboard", "ci-dashboard-flaky-read")
], "retain only the two existing browser policy targets")

api_external = load("api-clients-secret.yaml")
require(api_external.get("apiVersion") == "external-secrets.io/v1"
        and api_external.get("kind") == "ExternalSecret"
        and api_external.get("metadata", {}).get("name") == "ci-dashboard-api-clients"
        and api_external.get("metadata", {}).get("namespace") == "apps",
        "API clients must have a separate apps ExternalSecret")
require(api_external.get("spec") == {
    "refreshInterval": "1h",
    "secretStoreRef": {"name": "ee-gcp-sm-apps", "kind": "ClusterSecretStore"},
    "target": {"name": "ci-dashboard-api-clients", "creationPolicy": "Owner"},
    "dataFrom": [{"extract": {"key": "ci-dashboard-api-clients"}}],
}, "API config must sync only the dedicated hash configuration, not OAuth/raw keys")

def contains_disallowed_config(value):
    if isinstance(value, str):
        return value in ("CI_DASHBOARD_API_CLIENTS_JSON", "ci-dashboard-api-clients",
                         "CI_DASHBOARD_AUTH_DISABLED")
    if isinstance(value, dict):
        return any(contains_disallowed_config(key) or contains_disallowed_config(item)
                   for key, item in value.items())
    return isinstance(value, list) and any(contains_disallowed_config(item) for item in value)

def sanitized_app_api_env(obj):
    if (obj.get("kind") == "HelmRelease"
            and obj.get("metadata", {}).get("namespace") == "apps"
            and obj["metadata"].get("name") == "ci-dashboard"):
        app_env = obj["spec"]["values"]["env"]
        matches = [item for item in app_env if item.get("name") == "CI_DASHBOARD_API_CLIENTS_JSON"]
        require(len(matches) == 1 and matches[0] == {
            "name": "CI_DASHBOARD_API_CLIENTS_JSON",
            "valueFrom": {"secretKeyRef": {"name": "ci-dashboard-api-clients", "key": "clients.json"}},
        }, "require one exact non-optional app API config secretKeyRef")
        # Exempt only the validated slot; scan every other field as before.
        obj = copy.deepcopy(obj)
        obj["spec"]["values"]["env"].remove(matches[0])
    return obj

def has_envfrom_prefix(value):
    if isinstance(value, dict):
        return (any(item.get("prefix") for item in value.get("envFrom", []))
                or any(has_envfrom_prefix(item) for item in value.values()))
    return isinstance(value, list) and any(has_envfrom_prefix(item) for item in value)

for file in root.glob("*.yaml"):
    if file.name == "api-clients-secret.yaml":
        continue
    documents = subprocess.check_output(
        ["yq", "eval-all", "--tojson", "-I=0", "--no-doc", ".", str(file)], text=True,
    )
    parsed = [json.loads(line) for line in documents.splitlines()]
    require(not any(contains_disallowed_config(sanitized_app_api_env(obj)) for obj in parsed),
            "must not consume API config outside the app env or set auth bypass: " + file.name)
    require(not any(has_envfrom_prefix(obj) for obj in parsed),
            "must not introduce Dashboard envFrom prefixes: " + file.name)

# Native offline Flux accounts for effective namespaces and root patches. Render
# disposable copies: Flux dry-run edits its input Kustomization and .original.
repo = root.parents[2]
objects = []
for flux_file, expected_path in (
    ("clusters/gcp/02-apps.yaml", "apps/gcp"),
    ("infrastructure/gcp/gateways/gateway-config.yaml", "infrastructure/gcp/gateways/config"),
):
    definition = load(repo / flux_file)
    flux = definition["spec"]
    require(flux.get("path", "").removeprefix("./") == expected_path,
            "review Dashboard scope if Flux path changes: " + flux_file)
    require("postBuild" not in flux, "review any Flux postBuild addition: " + flux_file)
    with tempfile.TemporaryDirectory() as temporary:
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
        require(matches[0]["spec"] == routes[name]["spec"]
                and not matches[0]["metadata"].get("annotations"),
                "effective API-key route must retain its exact GET/header contract: " + name)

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

# Only the explicit key-format guard may attach. No OIDC fallback,
# credential pass-through, selectors, or inherited retry policies.
key_policy = {
    "targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}
                   for name in routes],
    "authorization": {"defaultAction": "Deny", "rules": [{
        "name": "dashboard-key-read", "action": "Allow", "operation": {"methods": ["GET"]},
        "cel": "size(request.headers['x-ci-dashboard-api-key']) == 43 && request.headers['x-ci-dashboard-api-key'].matches('^[A-Za-z0-9_-]+$')",
    }]},
}
for obj in objects:
    if (obj.get("kind") not in ("SecurityPolicy", "BackendTrafficPolicy")
            or not obj.get("apiVersion", "").startswith("gateway.envoyproxy.io/")):
        continue
    namespace = obj.get("metadata", {}).get("namespace", "default")
    spec = obj.get("spec", {})
    if (obj["kind"] == "SecurityPolicy" and namespace == "apps"
            and obj["metadata"]["name"] == "ci-dashboard-api-key"):
        require(spec == key_policy, "retain the exact Dashboard API key guard")
        continue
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

def effective(kind, name):
    matches = [obj for obj in objects if obj.get("kind") == kind
               and obj.get("metadata", {}).get("namespace", "default") == "apps"
               and obj["metadata"].get("name") == name]
    require(len(matches) == 1, "expected one effective apps/" + name)
    return matches[0]

require(effective("SecurityPolicy", "ci-dashboard-api-key")["spec"] == key_policy,
        "retain the effective Dashboard API key guard")
require(effective("ExternalSecret", "ci-dashboard-oidc")["spec"] == external["spec"],
        "retain the effective OIDC Secret projection")
require(effective("ExternalSecret", "ci-dashboard-api-clients")["spec"] == api_external["spec"],
        "retain the effective dedicated hash Secret")
require(effective("HTTPRoute", "ci-dashboard-flaky-read")["spec"] == flaky["spec"],
        "retain the effective flaky browser route")
require(effective("HelmRelease", "ci-dashboard")["spec"] == release["spec"],
        "review effective Dashboard release transforms")
require(effective("SecurityPolicy", "ci-dashboard-oidc")["spec"] == policy,
        "retain effective Dashboard Google/CSRF protection")
for obj in objects:
    if obj.get("kind") == "ExternalSecret" and obj["metadata"].get("namespace") == "apps" \
            and obj["metadata"]["name"] == "ci-dashboard-api-clients":
        continue
    require(not contains_disallowed_config(sanitized_app_api_env(obj)),
            "must not consume API config outside the app env or set auth bypass in effective resources")
    meta = obj.get("metadata", {})
    if meta.get("namespace") == "apps" and meta.get("name", "").startswith("ci-dashboard"):
        require(not has_envfrom_prefix(obj),
                "must not introduce effective Dashboard envFrom prefixes")
    if obj.get("kind") != "HTTPRoute":
        continue
    meta = obj["metadata"]
    require(not meta["name"].startswith("ci-dashboard-machine"),
            "must not activate unapproved machine routes")
    for rule in obj.get("spec", {}).get("rules", []):
        for match in rule.get("matches", []):
            path = match.get("path", {}).get("value", "")
            require(path != "/dashboard-api" and not path.startswith("/dashboard-api/"),
                    "must not activate the machine prefix")
        for backend in rule.get("backendRefs", []):
            if (backend.get("name") == "ci-dashboard"
                    and backend.get("namespace", meta.get("namespace", "default")) == "apps"
                    and backend.get("group", "") == "" and backend.get("kind", "Service") == "Service"):
                require(meta.get("namespace") == "apps" and meta["name"] in {
                    "ci-dashboard", "ci-dashboard-flaky-read", *routes},
                    "must not add an unapproved Dashboard route")
print("PASS: Dashboard app-only hash Secret and same-URL 17-path API-key routes agree; browser OIDC retained (static only)")
PY
