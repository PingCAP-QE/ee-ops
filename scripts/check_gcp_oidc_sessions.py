#!/usr/bin/env python3
"""Check rendered GCP browser sessions without reading any Kubernetes Secret."""

from check_gcp_gateway_tls import render

# Changing this requires a separate rollout PR. The upgrade and Portal guards
# independently prohibit activating a suffix during the infrastructure rollout.
ACTIVE = "independent"
LEGACY = {"accessToken": "ee-apps-access-token", "idToken": "ee-apps-id-token"}
SHARED = {"suffix": "ee-apps-v1"}
STAGES = {
    "independent": (None, LEGACY),
    "portal": (SHARED, LEGACY),
    "shared": (SHARED, SHARED),
    "withdrawn": ({"suffix": "ee-portal-recovery-v1"}, {"suffix": "tibuild-recovery-v1"}),
}
PORTAL = ("apps", "ee-portal-oidc")
BUILD = ("tibuild", "tibuild-v2-oidc")
APPROVAL = ("dl-approval", "dl-approval-oidc")
INDEPENDENT = {("dl", "dl-oidc"), ("apps", "ci-dashboard-oidc"),
               ("tekton-pipelines", "tekton-dashboard-oidc")}


def rendered_objects():
    paths = ("apps/gcp", "apps/gcp/dl/app", "apps/gcp/dl-approval/app", "apps/gcp/tekton/setup")
    return [d for path in paths for d in render(path)
            if d and d["kind"] in ("ExternalSecret", "SecurityPolicy", "HTTPRoute", "HelmRelease")]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_member(policy, secret, member, names):
    portal = member == PORTAL
    ref = member[1]
    target = "ee-portal" if portal else "v2-tibuild-v2"
    path = "/web" if portal else "/tibuild"
    host = "prow.pingcap.net" if portal else "%REQ(:authority)%"
    header = "X-EE-Portal-ID-Token" if portal else "X-Authzd-Id-Token"
    expected = {
        "provider": {"issuer": "https://accounts.google.com"},
        "clientIDRef": {"name": ref}, "clientSecret": {"name": ref},
        "forwardIDToken": {"header": header},
        "redirectURL": f"https://{host}{path}/oauth2/callback", "logoutPath": path + "/logout",
        "scopes": ["openid", "email", "profile"],
    }
    if names is not None:
        expected["cookieNames"] = names
    require(policy.get("oidc") == expected, f"{ref}: unexpected OIDC or cookie configuration")
    require(policy.get("csrf") == {} and policy.get("targetRefs") == [
        {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": target}
    ] and not ({"targetRef", "targetSelectors"} & policy.keys()), f"{ref}: unexpected target or CSRF")
    require(secret == {
        "refreshInterval": "1h",
        "secretStoreRef": {"name": "ee-gcp-sm", "kind": "ClusterSecretStore"},
        "target": {"name": ref, "creationPolicy": "Owner"},
        "dataFrom": [{"extract": {"key": "google-oauth2-client-ee-apps"}}],
    }, f"{ref}: unexpected OAuth client source")


def check(objects, stage):
    require(stage in STAGES, "unknown session stage")
    policies, secrets, routes = {}, {}, {}
    # The Portal route is rendered directly, TiBuild via chart values.
    route_keys = {("HTTPRoute", "apps", "ee-portal"): PORTAL, ("HelmRelease", "tibuild", "v2"): BUILD}
    for obj in objects:
        meta = obj["metadata"]
        key = (meta.get("namespace"), meta["name"])
        route = route_keys.get((obj["kind"], *key))
        if route:
            require(route not in routes, f"ambiguous browser route {route}")
            spec = obj["spec"]
            routes[route] = spec if route == PORTAL else spec["values"]["httpRoute"]
        elif obj["kind"] == "SecurityPolicy":
            require(key not in policies, f"duplicate policy {key}")
            policies[key] = obj["spec"]
        elif obj["kind"] == "ExternalSecret":
            target = (key[0], obj["spec"].get("target", {}).get("name", key[1]))
            if target in (PORTAL, BUILD):
                require(target == key and target not in secrets, f"ambiguous client source {target}")
                secrets[target] = obj["spec"]

    browsers = {key for key, spec in policies.items() if "oidc" in spec}
    require(browsers == INDEPENDENT | {PORTAL, BUILD, APPROVAL}, "unexpected browser policy inventory")
    for key, names in zip((PORTAL, BUILD), STAGES[stage]):
        check_member(policies[key], secrets.get(key), key, names)
        route = routes.get(key, {})
        hosts = ["prow.pingcap.net"] if key == PORTAL else ["prow.pingcap.net", "prow.tidb.net"]
        require(sorted(route.get("hostnames", [])) == hosts and route.get("parentRefs") == [
            {"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}
        ] and (key != BUILD or route.get("enabled") is True), f"{key}: unreviewed host or gateway")

    # Nonmembers may neither join by suffix nor claim a reserved name explicitly.
    for key in INDEPENDENT | {APPROVAL}:
        oidc = policies[key]["oidc"]
        require(isinstance(oidc, dict) and "cookieDomain" not in oidc, f"{key}: unexpected cookie domain")
        if key == APPROVAL:
            require(oidc.get("cookieNames") == LEGACY, "approval cookie names changed")
        else:
            require("cookieNames" not in oidc, f"{key}: expected policy-scoped cookie names")


if __name__ == "__main__":
    try:
        check(rendered_objects(), ACTIVE)
    except ValueError as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
    print(f"PASS: GCP browser session configuration ({ACTIVE})")
