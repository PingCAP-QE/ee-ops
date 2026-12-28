"""Exercise the rollout guard against changes to the actual GCP release."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_gcp_envoy_upgrade as guard


class EnvoyUpgradeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = guard.release_spec()
        cls.apps = guard.policies()

    def test_only_flux_can_manage_the_authzd_backend(self):
        name = "gcp-envoy-backend"
        resources = [o for o in guard.render("infrastructure/gcp")
                     if o and o["metadata"]["name"] == name]
        self.assertCountEqual([o["kind"] for o in resources],
                              ["ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"])
        for resource in resources:
            self.assertNotIn("namespace", resource["metadata"])
        specs = {o["kind"]: o["spec"] for o in resources}
        self.assertEqual(specs["ValidatingAdmissionPolicyBinding"],
                         {"policyName": name, "validationActions": ["Deny"]})
        policy = specs["ValidatingAdmissionPolicy"]
        self.assertEqual(policy["failurePolicy"], "Fail")
        self.assertNotIn("matchConditions", policy)
        self.assertEqual(policy["matchConstraints"], {"resourceRules": [{
            "apiGroups": ["gateway.envoyproxy.io"], "apiVersions": ["*"],
            "operations": ["CREATE", "UPDATE"], "resources": ["backends"],
        }]})
        # Exercise actual admission with server-side dry-runs before enabling Backend.
        rules = [v["expression"] for v in policy["validations"]]
        self.assertEqual(len(rules), 4)
        for constraint in ("system:serviceaccount:flux-system:kustomize-controller",
                           "request.namespace == 'ee-authz'", "object.metadata.name == 'authzd-mtls'",
                           "object.spec.type == 'KubernetesService'", "kubernetesService.port == 9002",
                           "kubernetesService.name == 'authzd-mtls'", "!object.spec.tls.insecureSkipVerify",
                           "authzd-mtls.ee-authz.svc", "authzd-ca", "eg-internal-authzd-client"):
            self.assertIn(constraint, " ".join(rules))

    def test_authzd_leaf_identities_and_usages(self):
        base = "infrastructure/gcp/cert-manager"
        leaves = {o["metadata"]["name"]: o["spec"] for o in guard.render(base + "/post")
                  if o["kind"] == "Certificate" and o["metadata"].get("namespace") == "ee-authz"}
        expected = {
            "authzd-mtls": ("authzd-server-tls", "authzd-mtls.ee-authz.svc", "server auth"),
            "eg-internal-authzd-client": ("eg-internal-authzd-client",
                                          "eg-internal-authzd-client.infra.svc", "client auth"),
        }
        self.assertEqual(set(leaves), set(expected))
        resources = guard.render(base)
        post, = [o["spec"] for o in resources if o["metadata"]["name"] == "cert-manager-post"]
        for name, (secret, dns, usage) in expected.items():
            spec = leaves[name]
            self.assertEqual(spec["issuerRef"], {"group": "cert-manager.io", "kind": "ClusterIssuer",
                                                 "name": "internal-ca"})
            self.assertEqual(spec["secretName"], secret)
            self.assertEqual(spec["dnsNames"], [dns])
            self.assertEqual(spec["usages"], ["digital signature", usage])
            self.assertEqual(spec["privateKey"]["rotationPolicy"], "Always")
            self.assertIn({"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
                           "name": name, "namespace": "ee-authz"}, post["healthChecks"])

    def test_git_base_reads_committed_release(self):
        self.assertIn(guard.versions("HEAD"), guard.STAGES)

    def test_flux_cannot_override_reviewed_release(self):
        owner = next(o for o in guard.render("infrastructure/gcp/gateways")
                     if o["metadata"]["name"] == "envoy-gateway-release")
        guard.check_owner(owner)
        for override in ({"patches": [{"patch": "[]"}]}, {"targetNamespace": "other"},
                         {"path": "./wrong"}, {"sourceRef": {"name": "other"}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                guard.check_owner({**owner, "spec": {**owner["spec"], **override}})

    def test_session_version_and_membership(self):
        guard.check_policies(self.apps)
        if guard.sessions.ACTIVE != "independent":
            for pair in guard.STAGES[:-1]:
                with self.assertRaisesRegex(ValueError, "downgrade"):
                    guard.check_policies(self.apps, pair)
        for name in ("ee-portal-oidc", "tibuild-v2-oidc", "ci-dashboard-oidc", "dl-approval-oidc", guard.sessions.GSA[1]):
            apps = copy.deepcopy(self.apps)
            apps[name]["oidc"]["cookieNames"] = {"suffix": "unreviewed"}
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "suffix"):
                guard.check_policies(apps)

    def test_missing_rendered_policies(self):
        for name in ("ee-portal-oidc", "tibuild-v2-oidc", "dl-approval-oidc", "tekton-dashboard-oidc", guard.sessions.GSA[1]):
            apps = self.apps.copy()
            del apps[name]
            with self.subTest(name=name), self.assertRaises(ValueError):
                guard.check_policies(apps)

    def test_stages_and_rollbacks(self):
        stages = [("v1.9.3", "v1.9.3"), ("v1.10.1", "v1.9.3"), ("v1.10.1", "v1.10.1")]
        for i, base in enumerate(stages):
            for j, candidate in enumerate(stages):
                with self.subTest(base=base, candidate=candidate):
                    if abs(i - j) <= 1:
                        guard.check_transition(base, candidate)
                    else:
                        with self.assertRaisesRegex(ValueError, "separate"):
                            guard.check_transition(base, candidate)
        for pair in [("v1.9.3", "v1.10.1"), ("v1.10.2", "v1.10.2")]:
            with self.assertRaises(ValueError):
                guard.check_transition(stages[0], pair)

    def test_unverified_asset_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            guard.verify_asset("gateway-helm-v1.10.1.tgz", b"truncated")

    def test_helm_must_not_own_crds(self):
        for section in ("install", "upgrade", "values"):
            spec = copy.deepcopy(self.release)
            spec[section]["crds"] = {"enabled": True} if section == "values" else "CreateReplace"
            with self.subTest(section=section), self.assertRaisesRegex(ValueError, "CRD"):
                guard.check_helm(spec)

    def test_release_overrides_cannot_bypass_rollout(self):
        for key, value in [("valuesFrom", [{"kind": "Secret", "name": "values"}]),
                           ("postRenderers", [{"kustomize": {}}])]:
            spec = copy.deepcopy(self.release)
            spec[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "overrides"):
                guard.check_helm(spec)
        spec = copy.deepcopy(self.release)
        spec["values"]["global"] = {"images": {"envoyGateway": {"image": "other"}}}
        with self.assertRaisesRegex(ValueError, "image"):
            guard.check_helm(spec)

    def test_mixed_proxy_compatibility(self):
        spec = copy.deepcopy(self.release)
        spec["chart"]["spec"]["version"] = "v1.10.1"
        spec["values"].pop("config", None)
        with self.assertRaisesRegex(ValueError, "OIDCTokenCookieChunking"):
            guard.check_helm(spec)
        flags = {"disabled": ["OIDCTokenCookieChunking"]}
        spec["values"]["config"] = {"envoyGateway": {"runtimeFlags": flags}}
        guard.check_helm(spec)
        flags["disabled"].append("EnvoyProxyPatch")
        with self.assertRaisesRegex(ValueError, "EnvoyProxyPatch"):
            guard.check_helm(spec)

    def test_prune_and_managed_api(self):
        names = [k + ".gateway.envoyproxy.io" for k in (
            "backends", "backendtrafficpolicies", "clienttrafficpolicies",
            "envoyextensionpolicies", "envoypatchpolicies", "envoyproxies",
            "httproutefilters", "securitypolicies")]
        guard.check_crds(names)
        for invalid in [names[:-1], names + [names[0]], names + ["gateways.gateway.networking.k8s.io"]]:
            with self.assertRaisesRegex(ValueError, "CRD"):
                guard.check_crds(invalid)

    def test_jwt_and_issuer(self):
        guard.check_policies(self.apps)
        for name in ("ee-portal-oidc", "tibuild-v2-machine-jwt"):
            apps = copy.deepcopy(self.apps)
            apps[name]["jwt"]["providers"] = []
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "provider"):
                guard.check_policies(apps)
        apps = copy.deepcopy(self.apps)
        apps["tibuild-v2-oidc"]["oidc"]["provider"]["issuer"] = "http://example.org"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            guard.check_policies(apps)

    def test_premature_shared_sessions(self):
        apps = copy.deepcopy(self.apps)
        apps["ee-portal-oidc"]["oidc"]["cookieNames"] = {"suffix": "test"}
        with self.assertRaisesRegex(ValueError, "suffix"):
            guard.check_policies(apps)


if __name__ == "__main__":
    unittest.main()
