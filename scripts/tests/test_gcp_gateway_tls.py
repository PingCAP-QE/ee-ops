"""Ensure the TLS guard rejects regressions on credential-carrying edges."""

import contextlib
import copy
import importlib.util
import io
from pathlib import Path
import unittest


SPEC = importlib.util.spec_from_file_location(
    "gateway_tls", Path(__file__).resolve().parents[1] / "check_gcp_gateway_tls.py"
)
TLS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TLS)


class GatewayTLSGuardTest(unittest.TestCase):
    def test_gsa_management_tls(self):
        objects = TLS.render("apps/gcp/tibuild/gsa-onboarding")
        cert, = [o["spec"] for o in objects if o["kind"] == "Certificate"
                 and o["metadata"]["name"] == "gsa-management-tls"]
        policy, = [o["spec"] for o in objects if o["kind"] == "BackendTLSPolicy"
                   and o["metadata"]["name"] == "gsa-management"]
        self.assertEqual(cert["issuerRef"], {"kind": "ClusterIssuer", "name": "internal-ca"})
        self.assertIn("gsa-management.tibuild.svc", cert["dnsNames"])
        self.assertEqual(policy["targetRefs"], [
            {"group": "", "kind": "Service", "name": "gsa-management", "sectionName": "https"}])
        self.assertEqual(policy["validation"], {
            "hostname": "gsa-management.tibuild.svc",
            "caCertificateRefs": [{"group": "", "kind": "Secret", "name": cert["secretName"]}]})

    def test_gsa_catalog_tls(self):
        objects = TLS.render("apps/gcp/tibuild/gsa-onboarding")
        cert, = [o["spec"] for o in objects if o["kind"] == "Certificate"
                 and o["metadata"]["name"] == "gsa-credential-tls"]
        policy, = [o["spec"] for o in objects if o["kind"] == "BackendTLSPolicy"
                   and o["metadata"]["name"] == "gsa-catalog-portal"]
        self.assertEqual(cert["issuerRef"]["name"], "internal-ca")
        self.assertIn(policy["validation"]["hostname"], cert["dnsNames"])
        self.assertEqual(policy["targetRefs"], [
            {"group": "", "kind": "Service", "name": "gsa-catalog", "sectionName": "catalog"}])
        self.assertEqual(policy["validation"]["caCertificateRefs"],
                         [{"group": "", "kind": "Secret", "name": cert["secretName"]}])

    @classmethod
    def setUpClass(cls):
        cls.objects = TLS.render("infrastructure/gcp/gateways/config")
        cls.objects += TLS.render("infrastructure/gcp/cert-manager/post")
        cls.apps = TLS.yaml_objects(sorted((TLS.ROOT / "apps/gcp").rglob("*.yaml")))

    def test_current_configuration(self):
        with contextlib.redirect_stdout(io.StringIO()):
            TLS.check(self.objects, self.apps)

    def test_rejects_insecure_hops(self):
        def resource(objects, kind, name):
            return next(o["spec"] for o in objects
                        if o.get("kind") == kind and o["metadata"]["name"] == name)

        mutations = {
            "plaintext listener": lambda o: resource(o, "Gateway", "eg-internal")[
                "listeners"][0].update(protocol="HTTP"),
            "plaintext GKE backend": lambda o: resource(o, "HTTPRoute", "gke-to-envoy-route")[
                "rules"][0]["backendRefs"][0].update(port=80),
            "missing HTTPS appProtocol": lambda o: resource(o, "EnvoyProxy", "internal")[
                "provider"]["kubernetes"]["envoyService"]["patch"]["value"]["spec"]["ports"][0].pop("appProtocol"),
            "wrong certificate identity": lambda o: resource(o, "BackendTLSPolicy", "eg-internal-backend")[
                "validation"].update(hostname="wrong.infra.svc"),
            "plaintext health probe": lambda o: resource(o, "HealthCheckPolicy", "eg-internal-health-check")[
                "default"]["config"].update(type="HTTP"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                objects = copy.deepcopy(self.objects)
                mutate(objects)
                with self.assertRaises(SystemExit):
                    TLS.check(objects, self.apps)

    def test_rejects_application_pinned_to_retired_listener(self):
        apps = copy.deepcopy(self.apps)
        for obj in TLS.walk(apps):
            parents = [p for p in obj.get("parentRefs", []) if p.get("name") == "eg-internal"]
            if parents:
                parents[0]["sectionName"] = "wildcard-pingcap-net-http"
                break
        else:
            self.fail("no application route found")
        with self.assertRaises(SystemExit):
            TLS.check(self.objects, apps)
