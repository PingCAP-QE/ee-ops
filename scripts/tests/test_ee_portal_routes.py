"""Negative cases exercise the same rendered route check used by GitOps CI."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class PortalRouteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source = Path(__file__).resolve().parents[2]
        self.guard = root / "scripts/check_ee_portal_routes.sh"
        self.guard.parent.mkdir()
        shutil.copy(source / "scripts" / self.guard.name, self.guard)
        self.portal = root / "apps/gcp/ee-portal"
        shutil.copytree(source / "apps/gcp/ee-portal", self.portal)
        shutil.copy(source / "apps/gcp/gsa-catalog-route.yaml", self.portal.parent)
        shutil.copytree(source / "apps/gcp/authzd/registry", self.portal.parent / "authzd/registry")
        (self.portal.parent / "kustomization.yaml").write_text("resources: [ee-portal, gsa-catalog-route.yaml]\n")

    def check(self):
        return subprocess.run(["bash", self.guard], capture_output=True, text=True)

    def test_workspace(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        for file, before, after in [
            ("release", "  values:\n", "  values:\n    registry: {configMapName: retired}\n"),
            ("route", "/web", "/ee"),
            ("route", "/web", "/tibuild"),
            ("route", "prow.pingcap.net", "prow.tidb.net"),
            ("route", "HEAD", "POST"),
            ("route", "namespace: ee-portal", "namespace: tibuild"),
            ("kustomization", "  - security-policy.yaml", ""),
            ("security-policy", "name: ee-portal\n", "name: unrelated\n"),
            ("security-policy", "optional: false", "optional: true"),
            ("security-policy", "oidc:\n", "oidc:\n    passThroughAuthHeader: true\n"),
            ("security-policy", "oidc:\n", "oidc:\n    cookieNames: {idToken: ee-apps-id-token}\n"),
            ("security-policy", "defaultAction: Deny", "defaultAction: Allow"),
            ("security-policy", "name: hd", "name: email"),
            ("security-policy", "[pingcap.com]", "[pingcap.com, example.org]"),
            ("security-policy", "[pingcap.com]", "[pingcap.com]\n              - name: email\n                values: [pilot@pingcap.com]"),
            ("security-policy", "claims:\n              - name: hd\n                values: [pingcap.com]", "claims: []"),
            ("reference-grant", "kind: Service", "kind: Secret"),
        ]:
            with self.subTest(file=file, mutation=after):
                path = self.portal / (file + ".yaml")
                original = path.read_text()
                self.assertIn(before, original)
                path.write_text(original.replace(before, after))
                try:
                    result = self.check()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("jq: error", result.stderr)
                finally:
                    path.write_text(original)

    def test_catalog_cannot_use_portal_prefix(self):
        path = self.portal.parent / "gsa-catalog-route.yaml"
        path.write_text(path.read_text().replace("/gsa/api/v1/upstreams", "/web/api/gsa/upstreams"))
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected Portal route", result.stderr)

    def test_retired_registry(self):
        directory = self.portal / "generated"
        directory.mkdir(exist_ok=True)
        (directory / "registry.json").write_text("{}")
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("retired Portal", result.stderr)
