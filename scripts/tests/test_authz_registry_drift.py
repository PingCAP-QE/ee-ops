"""Exercise the registry drift check offline, including ConfigMap discovery."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "apps/gcp/authzd/registry/registry-v1.json"


class RegistryDriftTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        kubectl = self.directory / "kubectl"
        kubectl.write_text("""#!/bin/sh
case "$*" in
  "-n ee-authz get deployment authzd -o jsonpath="*) echo authzd-registry-test ;;
  "-n ee-authz get configmap authzd-registry-test -o json") cat cm.json ;;
  *) exit 1 ;;
esac
""")
        kubectl.chmod(0o700)
        self.live = json.loads(REGISTRY.read_text())
        self.reviewed = json.loads(REGISTRY.read_text())

    def check(self, code, message):
        (self.directory / "reviewed.json").write_text(json.dumps(self.reviewed))
        data = {"registry-v1.json": json.dumps(self.live)}
        (self.directory / "cm.json").write_text(json.dumps({"data": data}))
        result = subprocess.run(
            ["bash", ROOT / "scripts/check_authz_registry_drift.sh", "--registry", "reviewed.json"],
            cwd=self.directory, capture_output=True, text=True,
            env={**os.environ, "PATH": str(self.directory) + os.pathsep + os.environ["PATH"]},
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertIn(message, result.stdout + result.stderr)

    def test_same_routes_in_different_order(self):
        self.live["routes"].reverse()
        self.check(0, "matches the reviewed file")

    def test_duplicate_live_id(self):
        self.live["routes"].append(self.live["routes"][0])
        self.check(1, "duplicate rule id")

    def test_duplicate_reviewed_id(self):
        self.reviewed["routes"].append(self.reviewed["routes"][0])
        self.check(1, "duplicate rule id")

    def test_unreviewed_top_level_key(self):
        self.live["unexpected"] = None
        self.check(1, "top-level")

    def test_unexpected_reviewed_key(self):
        self.reviewed["unexpected"] = True
        self.check(1, "top-level")

    def test_missing_id(self):
        del self.live["routes"][0]["id"]
        self.check(1, "invalid rule id")

    def test_new_null_field(self):
        self.live["routes"][0]["extra"] = None
        self.check(1, "extra")

    def test_mode_change(self):
        rule = self.live["routes"][0]
        rule["mode"] = "observe" if rule["mode"] == "enforce" else "enforce"
        self.check(1, "mode")


if __name__ == "__main__":
    unittest.main()
