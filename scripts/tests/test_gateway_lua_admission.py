"""Admission must precede any controller or data-plane change."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_gcp_gateway_tls import render


class AdmissionTest(unittest.TestCase):
    def test_lua_admission(self):
        name = "gcp-envoy-lua"
        resources = {o["kind"]: o["spec"] for o in render("infrastructure/gcp")
                     if o and o["metadata"]["name"] == name}
        self.assertEqual(set(resources), {"ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"})
        self.assertEqual(resources["ValidatingAdmissionPolicyBinding"],
                         {"policyName": name, "validationActions": ["Deny"]})
        policy = resources["ValidatingAdmissionPolicy"]
        self.assertEqual(policy["failurePolicy"], "Fail")
        self.assertEqual(policy["matchConstraints"], {"resourceRules": [{
            "apiGroups": ["gateway.envoyproxy.io"], "apiVersions": ["*"],
            "operations": ["CREATE", "UPDATE"], "resources": ["envoyextensionpolicies"]
        }]})
        self.assertNotIn("matchConditions", policy)
        rule, = policy["validations"]
        for clause in ("!has(object.spec.lua)", "request.namespace == 'infra'",
                       "object.metadata.name == 'prow-browser-cookies'",
                       "request.userInfo.username == 'system:serviceaccount:flux-system:kustomize-controller'",
                       "size(object.spec.lua) == 1", "object.spec.lua[0].type == 'Inline'",
                       "object.spec.targetRefs[0].name == 'eg-internal'",
                       "object.spec.targetRefs[0].kind == 'Gateway'"):
            self.assertIn(clause, rule["expression"])
