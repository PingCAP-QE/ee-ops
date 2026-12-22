#!/usr/bin/env python3
"""Validate the staged GKE Envoy rollout. Requires yq v4 and kustomize."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from check_gcp_gateway_tls import ROOT, render, yaml_objects
import check_gcp_oidc_sessions as sessions


DIR = Path("infrastructure/gcp/gateways/envoy-gateway")
OLD = "v1.9.3"
NEW = "v1.10.1"
STAGES = [(OLD, OLD), (NEW, OLD), (NEW, NEW)]  # CRDs, controller
CRDS = {kind + ".gateway.envoyproxy.io" for kind in (
    "backends", "backendtrafficpolicies", "clienttrafficpolicies",
    "envoyextensionpolicies", "envoypatchpolicies", "envoyproxies",
    "httproutefilters", "securitypolicies")}


SHA256 = {
    "v1.9.3-crds.yaml": "b339119f8f3a4046688fc96837b4129553f42c9998976913ef9dff25694d85cc",
    "v1.10.1-crds.yaml": "c312f475e7662dc8cc2c29f2d3cf23f7711bec6432e20026b7ab62d697bd8757",
    "gateway-helm-v1.9.3.tgz": "1a152513adbcdb0527d7bbe3ea9b090abeb87e4ec9f34b2c18ac8c37f3177541",
    "gateway-helm-v1.10.1.tgz": "dfbd40989c21e3a75434e45c5bbf0ecd4cdf5a05443861eaa4f1d80782cc3148",
}


def verify_asset(name, data):
    require(hashlib.sha256(data).hexdigest() == SHA256[name], f"{name}: unexpected digest")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(filename, base=None):
    path = DIR / filename
    if not base:
        return yaml_objects([ROOT / path])[0]
    data = subprocess.check_output(["git", "show", f"{base}:{path}"], cwd=ROOT)
    return json.loads(subprocess.check_output(["yq", "eval", "--tojson", ".", "-"], input=data))


def release_spec(base=None):
    return read("release-envoy-gateway.yaml", base)["spec"]


def versions(base=None):
    resources = read("kustomization.yaml", base)["resources"]
    for version in (OLD, NEW):
        url = f"https://github.com/envoyproxy/gateway/releases/download/{version}/envoy-gateway-crds.yaml"
        if resources.count(url) == 1:
            return version, release_spec(base)["chart"]["spec"]["version"]
    raise ValueError("expected the pinned Envoy-only CRD release asset")


def check_transition(before, after):
    require(before in STAGES and after in STAGES, "unreviewed CRD/controller version pair")
    require(abs(STAGES.index(before) - STAGES.index(after)) <= 1,
            "update CRDs and controller in separate PRs, including rollback")


def check_helm(spec):
    chart = spec["chart"]["spec"]
    require(chart["chart"] == "gateway-helm" and chart["sourceRef"] == {
        "kind": "HelmRepository", "name": "envoyproxy", "namespace": "infra"
    }, "unexpected Envoy chart source")
    require(not spec.get("valuesFrom") and not spec.get("postRenderers") and not chart.get("valuesFiles"),
            "review external Helm overrides before rollout")
    values = spec["values"]
    require(not values.get("global", {}).get("images") and not values.get("image"),
            "review image overrides before rollout")
    require(all(spec.get(key, {}).get("crds") == "Skip" for key in ("install", "upgrade"))
            and values.get("crds", {}).get("enabled") is False, "Helm must skip CRDs")
    flags = values.get("config", {}).get("envoyGateway", {}).get("runtimeFlags", {})
    disabled = flags.get("disabled", [])
    require(isinstance(disabled, list) and "EnvoyProxyPatch" not in disabled,
            "EnvoyProxyPatch is required for the HTTPS Service patch")
    if chart["version"] == NEW:
        require("OIDCTokenCookieChunking" in disabled,
                "disable OIDCTokenCookieChunking until all 1.39 proxies and rollback are retired")


def check_crds(names):
    require(set(names) == CRDS and len(names) == len(CRDS),
            "unexpected CRD inventory: preserve all eight Envoy CRDs and GKE ownership")


def check_owner(owner):
    spec = owner["spec"]
    require(owner["kind"] == "Kustomization" and owner["metadata"]["namespace"] == "infra"
            and spec["path"] == f"./{DIR}" and spec["targetNamespace"] == "infra"
            and spec["sourceRef"] == {"kind": "GitRepository", "name": "flux-system", "namespace": "flux-system"}
            and spec["prune"] is True, "unreviewed Flux release owner")
    require(not any(spec.get(key) for key in ("patches", "postBuild", "images", "components",
                                              "namePrefix", "nameSuffix")),
            "review Flux release overrides before rollout")


def policies():
    # The download, approval and Tekton trees reconcile separately from apps/gcp.
    docs = []
    for path in ("apps/gcp", "apps/gcp/dl/app", "apps/gcp/dl-approval/app", "apps/gcp/tekton/setup"):
        docs.extend(render(path))
    result = {}
    for obj in docs:
        if obj and obj.get("kind") == "SecurityPolicy":
            name = obj["metadata"]["name"]
            require(name not in result, f"ambiguous GCP SecurityPolicy name: {name}")
            result[name] = obj["spec"]
    return result


def check_policies(apps, versions_pair=(NEW, NEW)):
    members = {member[1]: names for member, names in zip(
        sessions.MEMBERS, sessions.STAGES[sessions.ACTIVE], strict=True)}
    if sessions.ACTIVE == "gsa":
        members[sessions.GITHUB[1]] = sessions.SHARED
        require(sessions.GITHUB[1] in apps, "missing GitHub policy browser policy")
        members[sessions.GSA[1]] = sessions.SHARED
        members[sessions.GSA_CATALOG[1]] = sessions.SHARED
        require({sessions.GSA[1], sessions.GSA_CATALOG[1]} <= apps.keys(),
                "missing GSA browser policy")
    require(sessions.ACTIVE == "independent" or versions_pair == (NEW, NEW),
            "withdraw session suffixes before gateway downgrade")
    require({"ee-portal-oidc", "tibuild-v2-machine-jwt", "tibuild-v2-oidc", "dl-approval-oidc",
             "dl-oidc", "tekton-dashboard-oidc", "github-token-broker-authz", "ci-dashboard-oidc"}
            <= apps.keys(), "missing rendered GCP SecurityPolicy")
    for name, spec in apps.items():
        oidc = spec.get("oidc")
        if oidc:
            require(oidc["provider"]["issuer"].startswith("https://"), f"{name}: HTTPS issuer required")
            if name in members:
                require(oidc.get("cookieNames") == members[name], f"{name}: unexpected session suffix or overrides")
            else:
                require("suffix" not in oidc.get("cookieNames", {}), f"{name}: nonmember suffix")
        providers = {p["name"] for p in spec.get("jwt", {}).get("providers", [])}
        for rule in spec.get("authorization", {}).get("rules", []):
            jwt = rule.get("principal", {}).get("jwt")
            if jwt is not None:
                require(jwt.get("provider") in providers, f"{name}: undefined JWT provider")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="PR base commit for enforcing one stage per PR")
    parser.add_argument("--artifacts", type=Path, help="also verify downloaded release and rollback files")
    args = parser.parse_args()
    if args.artifacts:
        for name in SHA256:
            verify_asset(name, (args.artifacts / name).read_bytes())
        print("PASS: both Envoy CRD assets and Helm chart packages match reviewed digests")
    after = versions()
    check_transition(versions(args.base) if args.base else after, after)
    owners = [o for o in render(DIR.parent) if o["metadata"]["name"] == "envoy-gateway-release"]
    require(len(owners) == 1, "expected a single Flux release owner")
    check_owner(owners[0])
    objects = render(DIR)
    check_crds([o["metadata"]["name"] for o in objects if o["kind"] == "CustomResourceDefinition"])
    sources = [o for o in objects if o["kind"] == "HelmRepository"]
    require(len(sources) == 1 and sources[0]["metadata"]["name"] == "envoyproxy"
            and sources[0]["spec"]["type"] == "oci"
            and sources[0]["spec"]["url"] == "oci://docker.io/envoyproxy",
            "review the Envoy HelmRepository before changing the upstream")
    releases = [o for o in objects if o["kind"] == "HelmRelease"]
    require(len(releases) == 1 and releases[0]["metadata"]["name"] == "envoy-gateway",
            "expected one Envoy HelmRelease")
    spec = releases[0]["spec"]
    require(spec == release_spec(), "unexpected overlay on Envoy HelmRelease")
    check_helm(spec)
    check_policies(policies(), after)
    print(f"PASS: GCP Envoy CRDs {after[0]}, controller {after[1]}, OIDC and JWT policies")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
