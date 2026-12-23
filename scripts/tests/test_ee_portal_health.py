"""Exercise the operator's pipeline without storing any access logs."""
import json
import subprocess
import sys
import unittest
from pathlib import Path


def event(path, code=200, host="prow.pingcap.net", method="GET", route=""):
    return json.dumps({":authority": host, "x-envoy-origin-path": path,
                       "response_code": code, "method": method, "route_name": route, "id": "private"})


class PortalHealthTest(unittest.TestCase):
    def report(self, *lines):
        result = subprocess.run(
            [sys.executable, Path(__file__).resolve().parents[1] / "ee_portal_health.py"],
            text=True, input="\n".join(lines), check=True, capture_output=True)
        self.assertNotIn("private", result.stdout + result.stderr)
        return result.stdout

    def test_boundaries(self):
        data = self.report(
            event("/web/assets/private.js", 404),
            event("/web/oauth2/callback?code=private", 302),
            event("/dl/grants/requests/private", 410),
            event("/dl/grants/api/v1/requests/private/approve", 409, method="POST"),
            event("/dl/grants/api/v1/requests/private", 200),
            event("/dl/grants/login", 302), event("/web", 200, "prow.pingcap.net:443"),
            event("/ee/api/private", 404, "prow.tidb.net"),
            event("/webhook"), event("/ee2"), event("/web", 200, "private"))
        rows = {r.split()[0]: list(map(int, r.split()[1:])) for r in data.splitlines()[1:]}
        # total, 2xx, 3xx, 401, 403, 404, 410, other 4xx, 5xx, other
        for name, col in [("assets", 5), ("session", 2), ("old-delivery", 6),
                          ("decisions", 7), ("delivery", 1), ("pages", 1), ("old-ee", 5)]:
            self.assertEqual(rows[name][col], 2 if name == "session" else 1)
        self.assertEqual(sum(row[0] for row in rows.values()), 8)

    def test_errors(self):
        data = self.report(*(event("/gsa-broker/api/v1/me", status)
                             for status in [401, 403, 404, 410, 429, 503, 0]))
        self.assertRegex(data, r"gsa\s+7\s+0\s+0(\s+1){7}\b")
        self.assertIn("NO DATA", self.report("private", "null", event("/other"),
                                             event("/web", "private"), event([])))

    def test_backend_paths_require_the_matching_route(self):
        delivery = "httproute/dl-approval/dl-approval-grants/rule/0"
        data = self.report(
            event("/api/v1/requests/private/reject", 200, method="POST", route=delivery),
            event("/api/v1/me", 200, route=delivery),
            event("/v1/upstreams/private/advisory-forks", route="httproute/apps/gsa-advisory-forks/rule/0"),
            event("/gsa/api/v1/upstreams/private/advisory-forks", 403),
            event("/api/v2/me", route="httproute/tibuild/v2-tibuild-v2/rule/0"),
            event("/api/v2/me", route="httproute/tibuild/v2-tibuild-v2-extra/rule/0"),
            event("/api/v1/me"), event("/v1/upstreams/private"))
        rows = {r.split()[0]: list(map(int, r.split()[1:])) for r in data.splitlines()[1:]}
        self.assertEqual(rows["catalog"][:5], [2, 1, 0, 0, 1])
        for key in ("build", "decisions", "delivery"):
            self.assertEqual(rows[key][0:2], [1, 1])
        self.assertEqual(sum(row[0] for row in rows.values()), 5)
