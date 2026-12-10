#!/usr/bin/env bash
# Stage B: require the app-only hash Secret env; no other consumers or machine routes.
# Requires Python 3, yq v4 and Flux. Later stages need reviewed guard/test changes.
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
             "flaky-read-route.yaml", "api-clients-secret.yaml"):
    require(name in resources, "kustomization.yaml must include " + name)

release = load("release.yaml")
require("postRenderers" not in release["spec"], "review any Dashboard Helm postRenderers addition")
require(release["spec"]["values"].get("httpRoute") == {
    "enabled": True,
    "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
    "hostnames": ["prow.tidb.net", "prow.pingcap.net"],
    "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/dashboard/"}}],
               "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                   "type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}}}]}],
}, "retain the enabled primary browser route and its exact hosts/parent/rewrite")
flaky = load("flaky-read-route.yaml", 'select(.kind == "HTTPRoute")')
require(flaky["spec"] == {
    "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
    "hostnames": ["prow.tidb.net", "prow.pingcap.net"],
    "rules": [{"matches": [{"method": "GET", "path": {"type": "Exact", "value":
                   path.replace("/api/v1/", "/dashboard/api/v1/", 1)}}],
               "filters": [{"type": "URLRewrite", "urlRewrite": {"path": {
                   "type": "ReplaceFullPath", "replaceFullPath": path}}}],
               "backendRefs": [{"name": "ci-dashboard", "port": 80}],
               "timeouts": {"request": "15s"}}
              for path in ("/api/v1/flaky/top-cases", "/api/v1/pages/flaky/period_comparison",
                           "/api/v1/pages/flaky/issue_case_rates")],
}, "retain the existing flaky browser GET/rewrite/timeout contract")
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
        }, "Stage B requires one exact non-optional app API config secretKeyRef")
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
            "Stage B must not consume API config outside the app env or set auth bypass: " + file.name)
    require(not any(has_envfrom_prefix(obj) for obj in parsed),
            "Stage B must not introduce Dashboard envFrom prefixes: " + file.name)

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

def effective(kind, name):
    matches = [obj for obj in objects if obj.get("kind") == kind
               and obj.get("metadata", {}).get("namespace", "default") == "apps"
               and obj["metadata"].get("name") == name]
    require(len(matches) == 1, "expected one effective apps/" + name)
    return matches[0]

require(effective("ExternalSecret", "ci-dashboard-oidc")["spec"] == external["spec"],
        "retain the effective OIDC Secret projection")
require(effective("ExternalSecret", "ci-dashboard-api-clients")["spec"] == api_external["spec"],
        "Stage B must retain the effective dedicated hash Secret")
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
            "Stage B must not consume API config outside the app env or set auth bypass in effective resources")
    meta = obj.get("metadata", {})
    if meta.get("namespace") == "apps" and meta.get("name", "").startswith("ci-dashboard"):
        require(not has_envfrom_prefix(obj),
                "Stage B must not introduce effective Dashboard envFrom prefixes")
    if obj.get("kind") != "HTTPRoute":
        continue
    meta = obj["metadata"]
    require(not meta["name"].startswith("ci-dashboard-machine"),
            "Stage B must not activate machine routes")
    for rule in obj.get("spec", {}).get("rules", []):
        for match in rule.get("matches", []):
            path = match.get("path", {}).get("value", "")
            require(path != "/dashboard-api" and not path.startswith("/dashboard-api/"),
                    "Stage B must not activate the machine prefix")
        for backend in rule.get("backendRefs", []):
            if (backend.get("name") == "ci-dashboard"
                    and backend.get("namespace", meta.get("namespace", "default")) == "apps"
                    and backend.get("group", "") == "" and backend.get("kind", "Service") == "Service"):
                require(meta.get("namespace") == "apps" and meta["name"] in {
                    "ci-dashboard", "ci-dashboard-flaky-read"},
                    "Stage B must not add a Dashboard route")
print("PASS: Dashboard Stage B requires app-only hash Secret env; no other API config consumers or machine routes (static only)")
PY
