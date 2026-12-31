"""Guard native Prow cookie filtering and its two trusted exceptions."""
from fnmatch import fnmatchcase
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_gcp_gateway_tls import render, yaml_objects, ROOT


class CookieBoundary(unittest.TestCase):
    def test_filter_order(self):
        objects = render("infrastructure/gcp/gateways/config")
        proxy, = [o["spec"] for o in objects if o["kind"] == "EnvoyProxy" and o["metadata"]["name"] == "internal"]
        self.assertEqual(proxy["filterOrder"], [
            {"name": "envoy.filters.http.ext_authz", "after": "envoy.filters.http.jwt_authn"},
        ])

    def test_native_cookie_boundary(self):
        # Only these exact rules may forward application cookies.
        trusted = {("prow", "prow", 0): ("prow-deck", "/"),
                   ("dl-approval", "dl-approval-grants", 0): ("dl-approval", "/dl/grants")}
        auth_headers = {"tibuild-v2-oidc": "x-authzd-id-token",
                        "tibuild-v2-machine-jwt": "authorization"}
        checked = set()
        for path in ("apps/gcp", "apps/gcp/prow/release", "apps/gcp/tekton/setup",
                     "apps/gcp/dl/app", "apps/gcp/dl-approval/app"):
            for obj in render(path):
                if not obj or obj["kind"] not in ("HTTPRoute", "HelmRelease", "SecurityPolicy"):
                    continue
                ns, name = obj["metadata"].get("namespace"), obj["metadata"]["name"]
                spec = obj["spec"]
                if obj["kind"] == "SecurityPolicy":
                    if ns == "tibuild" and name in auth_headers:
                        # gRPC ext_authz runs before the route's upstream header removal.
                        self.assertEqual(spec["extAuth"].get("headersToExtAuth"),
                                         [auth_headers.pop(name), "x-request-id"])
                    continue
                if obj["kind"] == "HelmRelease":
                    spec = spec.get("values", {}).get("httpRoute", {})
                if not any(p["name"] == "eg-internal" for p in spec.get("parentRefs", [])):
                    continue
                hosts = spec.get("hostnames") or ["*"]
                if not any(fnmatchcase(h, pattern) for h in ("prow.pingcap.net", "prow.tidb.net")
                           for pattern in hosts):
                    continue
                expected = ["prow.pingcap.net"]
                if (ns, name) == ("prow", "prow"):
                    expected.append("prow.tidb.net")
                    self.assertEqual(len(spec["rules"]), 1)
                self.assertEqual(sorted(hosts), expected, (ns, name))
                checked.add((ns, name))
                for i, rule in enumerate(spec["rules"]):
                    with self.subTest(namespace=ns, route=name, rule=i):
                        filters = rule.get("filters", [])
                        if (ns, name, i) in trusted:
                            backend, prefix = trusted.pop((ns, name, i))
                            self.assertEqual(rule["backendRefs"], [{"name": backend, "port": 80}])
                            self.assertEqual(rule["matches"], [{"path": {"type": "PathPrefix", "value": prefix}}])
                            self.assertTrue(all(f["type"] == "URLRewrite" for f in filters))
                            continue
                        for kind, header in (("RequestHeaderModifier", "cookie"),
                                             ("ResponseHeaderModifier", "set-cookie")):
                            modifiers = [f[kind[0].lower() + kind[1:]] for f in filters if f["type"] == kind]
                            self.assertEqual(len(modifiers), 1)
                            self.assertEqual(set(modifiers[0]), {"remove"})
                            self.assertIn(header, [h.lower() for h in modifiers[0]["remove"]])
                        self.assertFalse(any(b.get("filters") for b in rule.get("backendRefs", [])))
        self.assertFalse(trusted)
        self.assertFalse(auth_headers)
        self.assertTrue({("apps", "ee-portal"), ("apps", "ci-dashboard"), ("tibuild", "v2"),
                         ("prow", "prow-integrations"), ("tekton-pipelines", "tekton"), ("dl", "dl")} <= checked)

    def test_jenkins_standby_has_no_upstream(self):
        base = "apps/gcp/jenkins/beta"
        config, = [o["spec"] for o in render(base) if o["kind"] == "Kustomization"
                   and o["metadata"]["name"] == "jenkins-release"]
        variables = config["postBuild"]["substitute"]
        self.assertEqual(variables["INGRESS_HOST"], "prow.pingcap.net")
        self.assertEqual(variables["INGRESS_PATH"], "/jenkins")
        objects = render(base + "/release")
        # Include every parent. A direct external-https route would take
        # precedence over the GKE catch-all, bypassing Envoy entirely.
        route, = [o for o in objects if o["kind"] == "HTTPRoute"]
        response, = [o for o in objects if o["kind"] == "HTTPRouteFilter"]
        self.assertEqual(response["spec"], {"directResponse": {"statusCode": 503}})
        self.assertEqual(route["metadata"]["namespace"], "jenkins")
        self.assertEqual(response["metadata"]["namespace"], "jenkins")
        self.assertEqual(route["spec"], {
            "parentRefs": [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}],
            "hostnames": ["${INGRESS_HOST}"],
            "rules": [{
                "matches": [{"path": {"type": "PathPrefix", "value": "${INGRESS_PATH}"}}],
                "filters": [
                    {"type": "RequestHeaderModifier", "requestHeaderModifier": {"remove": ["Cookie"]}},
                    {"type": "ResponseHeaderModifier", "responseHeaderModifier": {"remove": ["Set-Cookie"]}},
                    {"type": "ExtensionRef", "extensionRef": {
                        "group": "gateway.envoyproxy.io", "kind": "HTTPRouteFilter",
                        "name": response["metadata"]["name"],
                    }},
                ],
            }],
        })

    def test_conflict_routes_never_forward(self):
        config = render("infrastructure/gcp/gateways/config")
        reject = "ee-cookie-conflict"
        response, = [o["spec"] for o in config if o["kind"] == "HTTPRouteFilter"
                     and o["metadata"]["name"] == reject]
        self.assertEqual(response["directResponse"]["statusCode"], 400)
        for name, prefix, hosts, methods in [
            ("ee-github-policy-cookie-conflict", "/github-broker/api/v1", ["prow.pingcap.net"], ["GET", "POST"]),
            ("ee-gsa-cookie-conflict", "/gsa-broker/api/v1", ["prow.pingcap.net"], ["GET"]),
            ("ee-approval-cookie-conflict", "/dl/grants", ["prow.pingcap.net"], [None]),
            (reject, "/web", ["prow.pingcap.net"], ["GET", "HEAD"]),
            ("ee-build-cookie-conflict", "/tibuild", ["prow.pingcap.net"],
             ["GET", "HEAD", "OPTIONS", "POST"]),
        ]:
            route, = [o for o in config if o["kind"] == "HTTPRoute" and o["metadata"]["name"] == name]
            self.assertEqual(route["metadata"]["namespace"], "infra")
            rules = []
            for key in ["IdToken", "AccessToken", "RefreshToken", "OauthHMAC", "OauthExpires"]:
                cookie = key + "-ee-apps-v1="
                pattern = rf"(^|.*;[ \t]*){cookie}.*;[ \t]*{cookie}.*"
                matches = []
                for method in methods:
                    path = ({"type": "Exact", "value": "/tibuild/api/v2/devbuilds"} if method == "POST" and prefix == "/tibuild"
                            else {"type": "PathPrefix", "value": prefix})
                    matches.append({"path": path, "headers": [
                        {"name": "Cookie", "type": "RegularExpression", "value": pattern}
                    ]})
                    if method:
                        matches[-1]["method"] = method
                if name == "ee-build-cookie-conflict":
                    for api, method in (("devbuilds", "GET"), ("builds", "GET"), ("builds", "POST")):
                        matches.append({
                            "method": method,
                            "path": {"type": "PathPrefix", "value": f"/tibuild/api/v2/{api}"},
                            "headers": matches[0]["headers"],
                        })
                if name == reject:
                    matches.append({
                        "method": "GET",
                        "path": {"type": "PathPrefix", "value": "/gsa/api/v1/upstreams"},
                        "headers": matches[0]["headers"],
                    })
                rules.append({"matches": matches, "filters": [
                    {"type": "ExtensionRef", "extensionRef": {
                        "group": "gateway.envoyproxy.io", "kind": "HTTPRouteFilter", "name": reject
                    }}
                ]})
            self.assertEqual(route["spec"], {"parentRefs": [{"name": "eg-internal"}],
                                             "hostnames": hosts, "rules": rules})

    def test_retired_tibuild_web_returns_404_without_forwarding(self):
        name = "tibuild-retired-web"
        resources = [o for o in render("apps/gcp/tibuild")
                     if o and o["metadata"].get("namespace") == "tibuild"
                     and o["metadata"]["name"] == name]
        route, = [o["spec"] for o in resources if o["kind"] == "HTTPRoute"]
        response, = [o["spec"] for o in resources if o["kind"] == "HTTPRouteFilter"]
        self.assertEqual(response, {"directResponse": {"statusCode": 404}})
        self.assertEqual(route["hostnames"], ["prow.pingcap.net"])
        self.assertEqual(route["parentRefs"], [{"kind": "Gateway", "name": "eg-internal", "namespace": "infra"}])
        rule, = route["rules"]
        self.assertEqual(rule["matches"], [
            {"path": {"type": "PathPrefix", "value": "/tibuild/web"}},
            {"path": {"type": "PathPrefix", "value": "/tibuild/assets"}},
        ])
        self.assertFalse(rule.get("backendRefs"))
        self.assertEqual(rule["filters"], [
            {"type": "RequestHeaderModifier", "requestHeaderModifier": {"remove": ["Cookie"]}},
            {"type": "ResponseHeaderModifier", "responseHeaderModifier": {"remove": ["Set-Cookie"]}},
            {"type": "ExtensionRef", "extensionRef": {
                "group": "gateway.envoyproxy.io", "kind": "HTTPRouteFilter", "name": name,
            }},
        ])

    def test_no_other_extension_or_cookie_routing(self):
        # Changing a header after authorization must never select a new backend.
        paths = [p for tree in ("apps/gcp", "infrastructure/gcp")
                 for p in (ROOT / tree).rglob("*.yaml")]
        for o in yaml_objects(sorted(paths)):
            if not o:
                continue
            self.assertNotEqual(o.get("kind"), "EnvoyExtensionPolicy", "review Gateway policy precedence")
            if o.get("kind") == "HTTPRoute":
                if (o["metadata"].get("namespace") == "infra"
                        and o["metadata"]["name"] in ("ee-cookie-conflict", "ee-build-cookie-conflict",
                                                         "ee-approval-cookie-conflict", "ee-gsa-cookie-conflict",
                                                         "ee-github-policy-cookie-conflict")):
                    # The rendered specs are exhaustively checked above.
                    continue
                spec = o["spec"]
            elif o.get("kind") == "HelmRelease":
                if (o["metadata"].get("namespace") == "infra"
                        and o["metadata"]["name"] in ("ee-cookie-conflict", "ee-build-cookie-conflict",
                                                         "ee-approval-cookie-conflict", "ee-gsa-cookie-conflict",
                                                         "ee-github-policy-cookie-conflict")):
                    # The rendered specs are exhaustively checked above.
                    continue
                spec = o["spec"].get("values", {}).get("httpRoute") or {}
            else:
                continue
            if not isinstance(spec, dict) or not any(p.get("name") == "eg-internal" for p in spec.get("parentRefs", [])):
                continue
            for rule in spec.get("rules", []):
                for match in rule.get("matches", []):
                    self.assertNotIn("cookie", [h["name"].lower() for h in match.get("headers", [])])
