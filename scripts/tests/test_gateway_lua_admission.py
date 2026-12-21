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
        self.assertEqual(rule["expression"], "!has(object.spec.lua)")

    def test_controller_has_no_script_support(self):
        releases = render("infrastructure/gcp/gateways/envoy-gateway")
        controller, = [o["spec"] for o in releases if o and o["kind"] == "HelmRelease"
                       and o["metadata"]["name"] == "envoy-gateway"]
        extensions = controller["values"]["config"]["envoyGateway"].get("extensionApis", {})
        self.assertFalse(extensions.get("enableLua"))
        self.assertNotIn("disableLua", extensions)
