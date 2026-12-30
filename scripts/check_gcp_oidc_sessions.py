#!/usr/bin/env python3
"""Check rendered GCP browser sessions without reading any Kubernetes Secret."""

import json

from check_gcp_gateway_tls import ROOT, render

# Change only together with the exact policy for the next rollout stage.
ACTIVE = "gsa"
LEGACY = {"accessToken": "ee-apps-access-token", "idToken": "ee-apps-id-token"}
SHARED = {"suffix": "ee-apps-v1"}
STAGES = {
    "independent": (None, LEGACY, LEGACY),
    "portal": (SHARED, LEGACY, LEGACY),
    "shared": (SHARED, SHARED, LEGACY),
    "delivery": (SHARED, SHARED, SHARED),
    "gsa": (SHARED, SHARED, SHARED),
    "delivery-withdrawn": (SHARED, SHARED, {"suffix": "approval-recovery-v1"}),
    "withdrawn": ({"suffix": "ee-portal-recovery-v1"}, {"suffix": "tibuild-recovery-v1"}, LEGACY),
}
PORTAL = ("apps", "ee-portal-oidc")
GITHUB = ("apps", "github-policy")
GSA_CATALOG = ("apps", "gsa-advisory-forks")
BUILD = ("tibuild", "tibuild-v2-oidc")
APPROVAL = ("dl-approval", "dl-approval-oidc")
GSA = ("tibuild", "gsa-management-oidc")
MEMBERS = (PORTAL, BUILD, APPROVAL)
WORKSPACE_READS = {
    ("dl", "dl-oidc"): ("X-DL-ID-Token", ["dl"]),
    ("apps", "ci-dashboard-oidc"): ("X-CI-Dashboard-ID-Token", ["ci-dashboard", "ci-dashboard-flaky-read"]),
    ("tekton-pipelines", "tekton-dashboard-oidc"): ("X-Tekton-ID-Token", ["tekton"]),
}


def rendered_objects():
    paths = ("apps/gcp", "apps/gcp/dl/app", "apps/gcp/dl-approval/app",
             "apps/gcp/dl-approval/prereq", "apps/gcp/tekton/setup")
    return [d for path in paths for d in render(path)
            if d and (d["kind"] in ("ExternalSecret", "SecurityPolicy", "HTTPRoute", "HelmRelease")
                      or (d["kind"] == "Deployment" and d["metadata"]["name"] == "authzd"))]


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
    targets = [target, "tibuild-v2-browser-builds"] if member == BUILD else [target]
    expected_targets = [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}
                        for name in targets]
    require(csrf_ok and policy.get("targetRefs") == expected_targets
            and not ({"targetRef", "targetSelectors"} & policy.keys()), f"{ref}: unexpected target or CSRF")
    require(secret == {
        "refreshInterval": "1h",
        "secretStoreRef": {"name": f"ee-gcp-sm-{member[0]}", "kind": "ClusterSecretStore"},
        "target": {"name": ref, "creationPolicy": "Owner"},
        "dataFrom": [{"extract": {"key": "google-oauth2-client-ee-apps"}}],
    }, f"{ref}: unexpected OAuth client source")


def google_provider(name, header):
    """Build the expected Google verifier for a single OIDC-forwarded header."""
    return {
        "name": name, "issuer": "https://accounts.google.com",
        "remoteJWKS": {"uri": "https://www.googleapis.com/oauth2/v3/certs"},
        "audiences": ["890604261603-al13mf4uv3g891tctf31pebp5ohavifk.apps.googleusercontent.com"],
        "extractFrom": {"headers": [{"name": header}]},
    }


def check_workspace_read(spec, name, header, targets):
    """Require the named routes to allow only verified Workspace reads."""
    oidc = spec.get("oidc", {})
    provider = google_provider("google-" + targets[0], header)
    require(spec.get("targetRefs") == [
        {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": target}
        for target in targets
    ] and not ({"targetRef", "targetSelectors"} & spec.keys()), f"{name}: unexpected policy targets")
    require(spec.get("csrf") == {} and "passThroughAuthHeader" not in oidc
            and oidc.get("provider") == {"issuer": provider["issuer"]}
            and oidc.get("clientIDRef") == oidc.get("clientSecret") == {"name": name}
            and oidc.get("forwardIDToken") == {"header": header}
            and spec.get("jwt") == {"optional": False, "providers": [provider]},
            f"{name}: require the Google ID token from this OIDC session")
    check_workspace_grant(spec, provider["name"], targets[0] + "-workspace-read", ["GET", "HEAD"])


def check_workspace_grant(spec, provider_name, rule_name, methods):
    require(spec.get("authorization") == {
        "defaultAction": "Deny",
        "rules": [{
            "name": rule_name, "action": "Allow",
            "operation": {"methods": methods},
            "principal": {"jwt": {"provider": provider_name,
                                  "claims": [{"name": "hd", "values": ["pingcap.com"]}]}},
        }],
    }, f"{rule_name}: require a verified Workspace identity and methods {methods}")


def check_build_authorization(spec, objects):
    """Check both the Gateway handoff and the mode of the serving authzd container."""
    deployments = [obj for obj in objects if obj["kind"] == "Deployment"
                   and obj["metadata"].get("namespace") == "ee-authz" and obj["metadata"]["name"] == "authzd"]
    require(len(deployments) == 1, "expected exactly one ee-authz/authzd Deployment")
    containers = deployments[0]["spec"]["template"]["spec"]["containers"]
    servers = [c for c in containers if c["name"] == "authzd"]
    require(len(servers) == 1, "expected exactly one authzd container in ee-authz/authzd")
    mode = "AUTHZD_DECISION_MODE"
    modes = [env for env in servers[0].get("env", []) if env["name"] == mode]
    require(len(modes) == 1, f"authzd must define {mode} exactly once")
    require(modes[0] == {"name": mode, "value": "enforce"},
            "authzd must enforce decisions for TiBuild browser requests")
    # TiBuild has its own per-operation grants, including authorized writes.
    require(spec.get("extAuth") == {
        "headersToExtAuth": ["x-authzd-id-token", "x-request-id"],
        "failOpen": False, "timeout": "2s", "statusOnError": 503,
        "contextExtensions": [{"name": "identity_mode", "value": "browser"},
                              {"name": "route_id", "value": "tibuild-v2-browser"}],
        "grpc": {"backendRefs": [{"group": "gateway.envoyproxy.io", "kind": "Backend",
                                  "name": "authzd-mtls", "namespace": "ee-authz"}]},
    }, "TiBuild must authorize browser requests through authzd over mTLS")


def check_gsa(policies, routes):
    # GSA uses the existing Portal callback and the TiBuild client in the
    # same namespace. Both are pinned separately by the member checks.
    spec = policies[GSA]
    expected_oidc = dict(policies[PORTAL]["oidc"], cookieNames=SHARED,
                         clientIDRef={"name": BUILD[1]}, clientSecret={"name": BUILD[1]},
                         forwardIDToken={"header": "X-Gsa-Id-Token"})
    provider = google_provider("google-gsa", "X-Gsa-Id-Token")
    require(spec == {
        "targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute",
                        "name": "gsa-management"}],
        "csrf": {}, "oidc": expected_oidc,
        "jwt": {"optional": False, "providers": [provider]},
        "authorization": {"defaultAction": "Deny", "rules": [{
            "name": "gsa-workspace", "action": "Allow",
            "principal": {"jwt": {"provider": "google-gsa",
                                   "claims": [{"name": "hd", "values": ["pingcap.com"]}]}}
        }]},
    }, "unexpected GSA identity boundary")
    require(routes.get(GSA) == {
        "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
        "hostnames": ["prow.pingcap.net"],
        "rules": [{
            "matches": [{"method": "GET", "path": {"type": "PathPrefix",
                                                   "value": "/gsa-broker/api/v1"}}],
            "backendRefs": [{"name": "gsa-management", "port": 9443}],
            "filters": [
                {"type": "RequestHeaderModifier", "requestHeaderModifier": {"remove": [
                    "Authorization", "Cookie", "X-User-Id", "X-User-Email", "X-User-Name",
                    "X-Authzd-Id-Token", "X-EE-Portal-ID-Token", "X-Approval-Id-Token"]}},
                {"type": "ResponseHeaderModifier", "responseHeaderModifier": {"remove": ["Set-Cookie"]}},
            ],
        }],
    }, "unexpected GSA route or backend")


def check_gsa_catalog(policies, routes):
    # The GSA API uses the Portal OAuth client and callback on the same host.
    gsa = policies[GSA_CATALOG]
    require(gsa["oidc"] == {**policies[PORTAL]["oidc"], "forwardIDToken": {"header": "X-Authzd-Id-Token"}},
            "GSA must reuse the Portal OAuth session")
    require(gsa.get("targetRefs") == [
        {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": GSA_CATALOG[1]}
    ] and not ({"targetRef", "targetSelectors"} & gsa.keys()), "unexpected GSA security policy target")
    route = routes.get(GSA_CATALOG, {})
    portal = routes[PORTAL]
    require(route.get("hostnames") == portal["hostnames"] and route.get("parentRefs") == portal["parentRefs"],
            "unexpected GSA session host or gateway")


def github_rules():
    registry = ROOT / "apps/gcp/authzd/registry/registry-v1.json"
    return [r for r in json.loads(registry.read_text())["routes"] if r["route"] == GITHUB[1]]


def check_github_rules(rules):
    read = {"object": "capability:github.policy.read", "principal_source": "google_workspace_email", "relation": "read"}
    invoke = {"object": "capability:github.policy.simulate", "relation": "invoke"}
    expected = []
    for suffix in ("me", "policies", "status", "simulations"):
        post = suffix == "simulations"
        expected.append({
            "id": "github-policy-" + suffix, "host": "prow.pingcap.net", "route": GITHUB[1],
            "method": "POST" if post else "GET", "path": "/github-broker/api/v1/" + suffix,
            "priority": 100, "mode": "enforce", "checks": [read, invoke] if post else [read],
        })
    require(sorted(rules, key=lambda r: r["id"]) == sorted(expected, key=lambda r: r["id"]),
            "unexpected GitHub policy grants")


def check_github(policies, routes):
    check_github_rules(github_rules())
    require(policies[GITHUB] == {
        "targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": GITHUB[1]}],
        "oidc": {**policies[PORTAL]["oidc"], "forwardIDToken": {"header": "X-Authzd-Id-Token"}},
        "csrf": {},
        "extAuth": {
            "headersToExtAuth": ["x-authzd-id-token", "x-request-id"],
            "failOpen": False, "timeout": "2s", "statusOnError": 503,
            "contextExtensions": [{"name": "identity_mode", "value": "browser"},
                                  {"name": "route_id", "value": GITHUB[1]}],
            "grpc": {"backendRefs": [{"group": "gateway.envoyproxy.io", "kind": "Backend",
                                      "name": "authzd-mtls", "namespace": "ee-authz"}]},
        },
    }, "GitHub must authenticate via the Portal session and require authzd over mTLS")
    require(routes.get(GITHUB) == {
        "parentRefs": routes[PORTAL]["parentRefs"], "hostnames": ["prow.pingcap.net"],
        "rules": [{
            "matches": [{"method": m, "path": {"type": "PathPrefix", "value": "/github-broker/api/v1"}}
                        for m in ("GET", "POST")],
            "filters": [
                {"type": "RequestHeaderModifier", "requestHeaderModifier": {"remove": [
                    "Authorization", "Cookie", "X-User-Id", "X-User-Email", "X-User-Name",
                    "X-Gsa-Id-Token", "X-EE-Portal-ID-Token", "X-Approval-Id-Token"]}},
                {"type": "ResponseHeaderModifier", "responseHeaderModifier": {"remove": ["Set-Cookie"]}},
            ],
            "backendRefs": [{"name": "github-policy", "namespace": "github-token-broker", "port": 9443}],
        }],
    }, "unexpected GitHub management route")


def check(objects, stage):
    require(stage in STAGES, "unknown session stage")
    policies, secrets, routes = {}, {}, {}
    # The Portal route is rendered directly, TiBuild via chart values.
    route_keys = {("HTTPRoute", "apps", "ee-portal"): PORTAL, ("HelmRelease", "tibuild", "v2"): BUILD,
                  ("HTTPRoute", "apps", "gsa-advisory-forks"): GSA_CATALOG,
                  ("HTTPRoute", "dl-approval", "dl-approval-grants"): APPROVAL}
    route_keys[("HTTPRoute", *GITHUB)] = GITHUB
    route_keys[("HTTPRoute", "tibuild", "gsa-management")] = GSA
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
    expected = set(WORKSPACE_READS) | set(MEMBERS)
    if stage == "gsa":
        expected.update((GSA, GSA_CATALOG, GITHUB))
    else:
        require(not ({GSA, GSA_CATALOG, GITHUB} & (routes.keys() | policies.keys())),
                "withdraw the GSA routes before unsharing")
    require(browsers == expected, "unexpected browser policy inventory")
    for key, names in zip(MEMBERS, STAGES[stage], strict=True):
        check_member(policies[key], secrets.get(key), key, names)
        route = routes.get(key, {})
        hosts = ["prow.pingcap.net"]
        require(sorted(route.get("hostnames", [])) == hosts and route.get("parentRefs") == [
            {"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}
        ] and (key != BUILD or route.get("enabled") is True), f"{key}: unreviewed host or gateway")

        if key == APPROVAL:
            provider = google_provider("google-approval", "X-Approval-Id-Token")
            require(policies[key].get("jwt") == {"optional": False, "providers": [provider]},
                    "approval requires the ID token from this OIDC session")
            check_workspace_grant(policies[key], provider["name"], "approval-workspace", ["GET", "HEAD", "POST"])
            rules = route.get("rules", [])
            require(len(rules) == 1 and rules[0].get("matches") == [
                {"path": {"type": "PathPrefix", "value": "/dl/grants"}}
            ], "unexpected approval path")

    if stage == "gsa":
        check_gsa(policies, routes)
        check_gsa_catalog(policies, routes)
        check_github(policies, routes)

    # Nonmembers may neither join by suffix nor claim a reserved name explicitly.
    check_build_authorization(policies[BUILD], objects)
    for key, (header, targets) in WORKSPACE_READS.items():
        check_workspace_read(policies[key], key[1], header, targets)
        oidc = policies[key]["oidc"]
        require(isinstance(oidc, dict) and "cookieDomain" not in oidc, f"{key}: unexpected cookie domain")
        require("cookieNames" not in oidc, f"{key}: expected policy-scoped cookie names")


if __name__ == "__main__":
    try:
        check(rendered_objects(), ACTIVE)
    except ValueError as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
    print(f"PASS: GCP browser session configuration ({ACTIVE})")
