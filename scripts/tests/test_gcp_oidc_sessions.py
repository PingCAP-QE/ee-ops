"""Exercise exact policy membership and credential wiring without real credentials."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_gcp_oidc_sessions as sessions


class BrowserSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.objects = sessions.rendered_objects()

    def setUp(self):
        self.docs = copy.deepcopy(self.objects)
        self.portal = self.spec("ee-portal-oidc")
        self.gsa = self.spec("gsa-advisory-forks")
        self.build = self.spec("tibuild-v2-oidc")
        self.approval = self.spec("dl-approval-oidc")

    def spec(self, name, kind="SecurityPolicy"):
        return next(d["spec"] for d in self.docs if d["kind"] == kind and d["metadata"]["name"] == name)

    def share(self):
        for spec in (self.portal, self.gsa, self.build):
            spec["oidc"]["cookieNames"] = {"suffix": "ee-apps-v1"}

    def test_workspace_read_only(self):
        for _, name in sessions.WORKSPACE_READS:
            policy = self.spec(name)
            rule = policy["authorization"]["rules"][0]
            provider = policy["jwt"]["providers"][0]
            for obj, key, bad in (
                (policy, "authorization", {}),
                (policy, "targetRefs", policy["targetRefs"][:-1]),
                (policy["oidc"], "forwardIDToken", {"header": "X-User-Email"}),
                (policy["jwt"], "optional", True),
                (provider, "audiences", ["another-client"]),
                (provider, "extractFrom", {"headers": [{"name": "Authorization"}]}),
                (policy["authorization"], "defaultAction", "Allow"),
                (rule, "operation", {"methods": ["GET", "HEAD", "POST"]}),
                (rule["principal"]["jwt"], "claims", []),
                (rule["principal"]["jwt"]["claims"][0], "values", ["other.example"]),
            ):
                with self.subTest(policy=name, field=key):
                    original = obj[key]
                    obj[key] = bad
                    with self.assertRaises(ValueError):
                        sessions.check(self.docs, sessions.ACTIVE)
                    obj[key] = original

    def test_authzd_requires_exact_serving_container(self):
        containers = self.spec("authzd", "Deployment")["template"]["spec"]["containers"]
        next(c for c in containers if c["name"] == "authzd")["name"] = "authzd-sidecar"
        with self.assertRaisesRegex(ValueError, "exactly one authzd container"):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_authzd_requires_one_enforcing_mode(self):
        containers = self.spec("authzd", "Deployment")["template"]["spec"]["containers"]
        server = next(c for c in containers if c["name"] == "authzd")
        mode = "AUTHZD_DECISION_MODE"
        others = [e for e in server["env"] if e["name"] != mode]
        for values in ([], ["enforce", "observe"], ["observe"], ["off"]):
            server["env"] = others + [{"name": mode, "value": value} for value in values]
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "authzd must"):
                sessions.check(self.docs, sessions.ACTIVE)

    def test_tibuild_requires_browser_authorization(self):
        ext = self.build["extAuth"]
        for obj, key, bad in (
            (self.build, "extAuth", {}),
            (ext, "failOpen", True),
            (ext, "contextExtensions", []),
            (ext["grpc"], "backendRefs", [{"name": "authzd", "port": 9002}]),
        ):
            with self.subTest(field=key):
                original = obj[key]
                obj[key] = bad
                with self.assertRaises(ValueError):
                    sessions.check(self.docs, sessions.ACTIVE)
                obj[key] = original

    def test_github_route_requires_backend_authzd(self):
        route = self.spec("github-policy", "HTTPRoute")
        policy = self.spec("github-policy")
        rule = route["rules"][0]
        for target, key, bad in [
            (policy, "csrf", None),
            (policy["extAuth"], "failOpen", True),
            (policy["extAuth"]["grpc"], "backendRefs", [{"name": "authzd", "namespace": "ee-authz", "port": 9002}]),
            (policy["extAuth"], "contextExtensions", []),
            (policy["oidc"], "forwardIDToken", {"header": "X-User-Email"}),
            (rule, "filters", []),
            (rule, "matches", [{"method": "POST"}]),
            (rule, "backendRefs", [{"name": "github-token-broker", "port": 443}]),
        ]:
            old = target[key]
            target[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                sessions.check(self.docs, sessions.ACTIVE)
            target[key] = old

    def test_github_simulation_needs_read_and_invoke(self):
        rules = sessions.github_rules()
        sessions.check_github_rules(rules)
        simulation = next(r for r in rules if r["method"] == "POST")
        for checks in [[], simulation["checks"][:1], simulation["checks"][1:]]:
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                sessions.check_github_rules([{**r, "checks": checks} if r is simulation else r for r in rules])

    def test_gsa_gateway_boundary(self):
        route = self.spec("gsa-management", "HTTPRoute")
        policy = self.spec("gsa-management-oidc")
        changes = [
            (route, "hostnames", ["prow.tidb.net"]),
            (route["rules"][0], "matches", [{"method": "POST"}]),
            (route["rules"][0], "backendRefs", [{"name": "gsa-onboarding", "port": 8443}]),
            (route["rules"][0], "filters", []),
            (policy["oidc"], "cookieNames", {"suffix": "other"}),
            (policy["oidc"], "redirectURL", "https://example.org"),
            (policy["jwt"], "optional", True),
            (policy["authorization"], "defaultAction", "Allow"),
        ]
        for spec, key, bad in changes:
            old = spec[key]
            spec[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                sessions.check(self.docs, sessions.ACTIVE)
            spec[key] = old

    def withdraw_gsa(self):
        self.docs = [o for o in self.docs if o["metadata"]["name"] not in
                     ("gsa-management", "gsa-management-oidc", "gsa-advisory-forks", "github-policy")]

    def test_rollout_and_withdrawal(self):
        self.withdraw_gsa()
        self.portal["oidc"].pop("cookieNames", None)
        self.gsa["oidc"].pop("cookieNames", None)
        self.approval["oidc"]["cookieNames"] = sessions.LEGACY.copy()
        self.build["oidc"]["cookieNames"] = sessions.LEGACY.copy()
        sessions.check(self.docs, "independent")
        self.portal["oidc"]["cookieNames"] = {"suffix": "ee-apps-v1"}
        self.gsa["oidc"]["cookieNames"] = {"suffix": "ee-apps-v1"}
        sessions.check(self.docs, "portal")
        with self.assertRaises(ValueError):
            sessions.check(self.docs, "shared")
        self.share()
        sessions.check(self.docs, "shared")
        with self.assertRaises(ValueError):
            sessions.check(self.docs, "independent")
        self.portal["oidc"]["cookieNames"] = {"suffix": "ee-portal-recovery-v1"}
        self.gsa["oidc"]["cookieNames"] = {"suffix": "ee-portal-recovery-v1"}
        self.build["oidc"]["cookieNames"] = {"suffix": "tibuild-recovery-v1"}
        sessions.check(self.docs, "withdrawn")
        self.build["oidc"]["cookieNames"] = self.portal["oidc"]["cookieNames"]
        with self.assertRaises(ValueError):
            sessions.check(self.docs, "withdrawn")

    def test_approval_join_and_withdrawal(self):
        with self.assertRaises(ValueError):
            sessions.check(self.docs, "delivery")
        self.withdraw_gsa()
        sessions.check(self.docs, "delivery")
        for names in (sessions.LEGACY, {"suffix": "approval-recovery-v1"}):
            self.approval["oidc"]["cookieNames"] = names
            with self.assertRaises(ValueError):
                sessions.check(self.docs, "delivery")
        sessions.check(self.docs, "delivery-withdrawn")
        with self.assertRaises(ValueError):
            sessions.check(self.docs, "shared")

    def test_approval_policy_and_route(self):
        self.withdraw_gsa()
        approval = self.approval["oidc"]
        jwt_config = self.approval["jwt"]
        provider = jwt_config["providers"][0]
        grant = self.approval["authorization"]["rules"][0]
        route = self.spec("dl-approval-grants", "HTTPRoute")
        secret = self.spec("dl-approval-oidc", "ExternalSecret")
        # Each subtest changes just one field and restores it before the next case.
        for obj, key, value in (
            (approval, "provider", {"issuer": "https://example.org"}),
            (approval, "forwardIDToken", {"header": "X-Authzd-Id-Token"}),
            (approval, "scopes", ["email"]),
            (approval, "logoutPath", "/web/logout"),
            (approval, "redirectURL", "https://example.org"),
            (approval, "cookieDomain", "pingcap.net"),
            (secret, "dataFrom", []),
            (route, "hostnames", ["prow.tidb.net"]),
            (route["rules"][0], "matches", []),
            (self.approval, "targetRefs", []),
            (self.approval, "targetSelectors", []),
            (jwt_config, "optional", True),
            (provider, "audiences", ["another-client"]),
            (provider, "issuer", "https://example.org"),
            (provider, "remoteJWKS", {}),
            (provider, "extractFrom", {"headers": [{"name": "Authorization"}]}),
            (self.approval["authorization"], "defaultAction", "Allow"),
            (grant["principal"]["jwt"], "claims", []),
            (grant["principal"]["jwt"]["claims"][0], "values", ["example.org"]),
            (grant["operation"], "methods", ["GET", "HEAD"]),
            (grant["operation"], "methods", ["GET", "HEAD", "POST", "DELETE"]),
        ):
            old = obj.copy()
            obj[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                sessions.check(self.docs, "delivery")
            obj.clear()
            obj.update(old)

    def test_partial_and_mixed_cookies(self):
        for names in (sessions.LEGACY, {"suffix": "other"},
                      {"suffix": "ee-apps-v1", "idToken": "legacy"}, {}):
            self.share()
            self.build["oidc"]["cookieNames"] = names
            with self.subTest(names=names), self.assertRaises(ValueError):
                sessions.check(self.docs, sessions.ACTIVE)

    def test_oidc_options(self):
        self.share()
        for key, value in (("cookieDomain", "pingcap.net"), ("clientIDRef", {"name": "other"}),
                           ("clientSecret", {"name": "other"}), ("passThroughAuthHeader", True),
                           ("forwardIDToken", {"header": "X-User-Email"}), ("logoutPath", "/web/logout"),
                           ("redirectURL", "https://example.org"), ("scopes", ["email"])):
            old = self.build["oidc"]
            self.build["oidc"] = {**old, key: value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                sessions.check(self.docs, sessions.ACTIVE)
            self.build["oidc"] = old

    def test_external_secret_source(self):
        self.spec("tibuild-v2-oidc", "ExternalSecret")["dataFrom"][0]["extract"]["key"] = "other"
        with self.assertRaises(ValueError):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_nonmember_collisions(self):
        self.share()
        for names in ({"suffix": "ee-apps-v1"}, {"oauthHmac": "OauthHMAC-ee-apps-v1"},
                      {"idToken": "IdToken-ee-portal-recovery-v1"}):
            self.spec("ci-dashboard-oidc")["oidc"]["cookieNames"] = names
            with self.subTest(names=names), self.assertRaises(ValueError):
                sessions.check(self.docs, sessions.ACTIVE)

    def test_no_machine_login(self):
        self.spec("tibuild-v2-machine-jwt")["oidc"] = self.build["oidc"]
        with self.assertRaises(ValueError):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_rendered_host_scope(self):
        self.share()
        self.spec("ee-portal", "HTTPRoute")["hostnames"].append("prow.tidb.net")
        with self.assertRaises(ValueError):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_member_target(self):
        self.portal["targetRefs"][0]["name"] = "other"
        with self.assertRaises(ValueError):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_no_duplicate_policy(self):
        self.docs.append(next(d for d in self.docs if d["kind"] == "SecurityPolicy"))
        with self.assertRaises(ValueError):
            sessions.check(self.docs, sessions.ACTIVE)

    def test_gsa_matches_the_portal_oauth_session(self):
        self.gsa["oidc"]["cookieNames"] = {"suffix": "gsa-other-session"}
        with self.assertRaisesRegex(ValueError, "GSA must reuse"):
            sessions.check(self.docs, sessions.ACTIVE)
