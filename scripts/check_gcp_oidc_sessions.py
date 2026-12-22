#!/usr/bin/env python3
"""Check rendered GCP browser sessions without reading any Kubernetes Secret."""

from check_gcp_gateway_tls import render

# Change only together with the exact policy for the next rollout stage.
ACTIVE = "delivery"
LEGACY = {"accessToken": "ee-apps-access-token", "idToken": "ee-apps-id-token"}
SHARED = {"suffix": "ee-apps-v1"}
STAGES = {
    "independent": (None, LEGACY, LEGACY),
    "portal": (SHARED, LEGACY, LEGACY),
    "shared": (SHARED, SHARED, LEGACY),
    "delivery": (SHARED, SHARED, SHARED),
    "delivery-withdrawn": (SHARED, SHARED, {"suffix": "approval-recovery-v1"}),
    "withdrawn": ({"suffix": "ee-portal-recovery-v1"}, {"suffix": "tibuild-recovery-v1"}, LEGACY),
}
PORTAL = ("apps", "ee-portal-oidc")
GSA = ("apps", "gsa-advisory-forks")
BUILD = ("tibuild", "tibuild-v2-oidc")
APPROVAL = ("dl-approval", "dl-approval-oidc")
MEMBERS = (PORTAL, BUILD, APPROVAL)
INDEPENDENT = {("dl", "dl-oidc"), ("apps", "ci-dashboard-oidc"),
               ("tekton-pipelines", "tekton-dashboard-oidc")}


def rendered_objects():
    paths = ("apps/gcp", "apps/gcp/dl/app", "apps/gcp/dl-approval/app",
             "apps/gcp/dl-approval/prereq", "apps/gcp/tekton/setup")
    return [d for path in paths for d in render(path)
            if d and d["kind"] in ("ExternalSecret", "SecurityPolicy", "HTTPRoute", "HelmRelease")]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_member(policy, secret, member, names):
    target, path, header = {
        PORTAL: ("ee-portal", "/web", "X-EE-Portal-ID-Token"),
        BUILD: ("v2-tibuild-v2", "/tibuild", "X-Authzd-Id-Token"),
        APPROVAL: ("dl-approval-grants", "/dl/grants", "X-Approval-Id-Token"),
    }[member]
    ref = member[1]
    host = "prow.pingcap.net" if member == PORTAL else "%REQ(:authority)%"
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
    csrf_ok = "csrf" not in policy if member == APPROVAL else policy.get("csrf") == {}
    require(csrf_ok and policy.get("targetRefs") == [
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
    route_keys = {("HTTPRoute", "apps", "ee-portal"): PORTAL, ("HelmRelease", "tibuild", "v2"): BUILD,
                  ("HTTPRoute", "apps", "gsa-advisory-forks"): GSA,
                  ("HTTPRoute", "dl-approval", "dl-approval-grants"): APPROVAL}
    for obj in objects:
        meta = obj["metadata"]
        key = (meta.get("namespace"), meta["name"])
        route = route_keys.get((obj["kind"], *key))
        if route:
            require(route not in routes, f"ambiguous browser route {route}")
            spec = obj["spec"]
            routes[route] = spec if route != BUILD else spec["values"]["httpRoute"]
        elif obj["kind"] == "SecurityPolicy":
            require(key not in policies, f"duplicate policy {key}")
            policies[key] = obj["spec"]
        elif obj["kind"] == "ExternalSecret":
            target = (key[0], obj["spec"].get("target", {}).get("name", key[1]))
            if target in MEMBERS:
                require(target == key and target not in secrets, f"ambiguous client source {target}")
                secrets[target] = obj["spec"]

    browsers = {key for key, spec in policies.items() if "oidc" in spec}
    require(browsers == INDEPENDENT | {PORTAL, GSA, BUILD, APPROVAL}, "unexpected browser policy inventory")
    for key, names in zip(MEMBERS, STAGES[stage], strict=True):
        check_member(policies[key], secrets.get(key), key, names)
        route = routes.get(key, {})
        hosts = ["prow.pingcap.net"]
        require(sorted(route.get("hostnames", [])) == hosts and route.get("parentRefs") == [
            {"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}
        ] and (key != BUILD or route.get("enabled") is True), f"{key}: unreviewed host or gateway")

        if key == APPROVAL:
            rules = route.get("rules", [])
            require(len(rules) == 1 and rules[0].get("matches") == [
                {"path": {"type": "PathPrefix", "value": "/dl/grants"}}
            ], "unexpected approval path")

    # Nonmembers may neither join by suffix nor claim a reserved name explicitly.
    for key in INDEPENDENT:
        oidc = policies[key]["oidc"]
        require(isinstance(oidc, dict) and "cookieDomain" not in oidc, f"{key}: unexpected cookie domain")
        require("cookieNames" not in oidc, f"{key}: expected policy-scoped cookie names")

    # The GSA API uses the Portal OAuth client and callback on the same host.
    gsa = policies[GSA]
    require(gsa["oidc"] == {**policies[PORTAL]["oidc"], "forwardIDToken": {"header": "X-Authzd-Id-Token"}},
            "GSA must reuse the Portal OAuth session")
    require(gsa.get("targetRefs") == [
        {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": GSA[1]}
    ] and not ({"targetRef", "targetSelectors"} & gsa.keys()), "unexpected GSA security policy target")
    route = routes.get(GSA, {})
    portal = routes[PORTAL]
    require(route.get("hostnames") == portal["hostnames"] and route.get("parentRefs") == portal["parentRefs"],
            "unexpected GSA session host or gateway")


if __name__ == "__main__":
    try:
        check(rendered_objects(), ACTIVE)
    except ValueError as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
    print(f"PASS: GCP browser session configuration ({ACTIVE})")
