"""Check the backend identities relied on by the Gateway cookie filter."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_gcp_gateway_tls import render, yaml_objects, ROOT


class CookieBoundary(unittest.TestCase):
    def test_filter_and_backend_identity(self):
        objects = render("infrastructure/gcp/gateways/config")
        proxy, = [o["spec"] for o in objects if o["kind"] == "EnvoyProxy" and o["metadata"]["name"] == "internal"]
        self.assertEqual(proxy["filterOrder"], [
            {"name": "envoy.filters.http.ext_authz", "after": "envoy.filters.http.jwt_authn"},
            {"name": "envoy.filters.http.lua", "before": "envoy.filters.http.ext_authz"},
        ])
        ext, = [o for o in objects if o["kind"] == "EnvoyExtensionPolicy"]
        self.assertEqual(ext["metadata"]["name"], "prow-browser-cookies")
        self.assertEqual(ext["spec"]["targetRefs"], [
            {"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "eg-internal"}
        ])
        for directory, route, backend, path in [
            ("prow/release", "prow", "prow-deck", "/"),
            ("dl-approval/app", "dl-approval-grants", "dl-approval", "/dl/grants"),
        ]:
            route_spec, = [o["spec"] for o in render("apps/gcp/" + directory)
                           if o and o["kind"] == "HTTPRoute" and o["metadata"]["name"] == route]
            rule = route_spec["rules"][0]
            self.assertEqual(rule["backendRefs"], [{"name": backend, "port": 80}])
            self.assertEqual(rule["matches"], [{"path": {"type": "PathPrefix", "value": path}}])

    def test_no_other_extension_or_cookie_routing(self):
        # Changing a header after authorization must never select a new backend.
        paths = [p for tree in ("apps/gcp", "infrastructure/gcp")
                 for p in (ROOT / tree).rglob("*.yaml")
                 if p != ROOT / "infrastructure/gcp/gateways/config/prow-browser-cookies.yaml"]
        for o in yaml_objects(sorted(paths)):
            if not o:
                continue
            self.assertNotEqual(o.get("kind"), "EnvoyExtensionPolicy", "review Gateway policy precedence")
            if o.get("kind") == "HTTPRoute":
                spec = o["spec"]
            elif o.get("kind") == "HelmRelease":
                spec = o["spec"].get("values", {}).get("httpRoute") or {}
            else:
                continue
            if not isinstance(spec, dict) or not any(p.get("name") == "eg-internal" for p in spec.get("parentRefs", [])):
                continue
            for rule in spec.get("rules", []):
                for match in rule.get("matches", []):
                    self.assertNotIn("cookie", [h["name"].lower() for h in match.get("headers", [])])
