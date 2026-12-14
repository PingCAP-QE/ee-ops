"""Run the deployed cleanup scripts against fake kubectl data; never contact a cluster."""

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
CLEANERS = ROOT / "infrastructure/gcp/cleaners/pod-cleaner"


def yaml_documents(path):
    # CI pins yq v4.6.1: use -j and suppress its YAML document separators.
    output = subprocess.check_output(["yq", "eval-all", "-j", "-I=0", "-N", ".", str(path)], text=True)
    return [json.loads(line) for line in output.splitlines() if line != "null"]


def pod(name, namespace="apps", ready=False, phase="Running", old=True):
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "creationTimestamp": "2020-01-01T00:00:00Z" if old else "2099-01-01T00:00:00Z",
        },
        "status": {
            "phase": phase,
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [{"ready": ready, "lastState": {"terminated": {"reason": "OOMKilled"}}}],
        },
    }


class PodCleanerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.namespaces = yaml_documents(CLEANERS / "configmap.yaml")[0]["data"]["CLEANUP_NAMESPACES"]
        cls.containers = {}
        for cleaner in ("oom", "notready"):
            doc = yaml_documents(CLEANERS / f"cronjob-{cleaner}-cleaner.yaml")[0]
            cls.containers[cleaner] = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]

    def run_cleaner(self, cleaner, pods, *, allowlist=None, fail=""):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "pods.json").write_text(json.dumps({"items": pods}))
            kubectl = temp / "kubectl"
            kubectl.write_text(r"""#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ['TEST_ROOT'])
args = sys.argv[1:]
with (root / 'calls.jsonl').open('a') as calls:
    calls.write(json.dumps(args) + '\n')
if args == ['get', 'pods', '-A', '-o', 'json']:
    if os.environ.get('TEST_FAIL') == 'get':
        sys.exit(1)
    print((root / 'pods.json').read_text())
elif args[:2] == ['delete', 'pod']:
    assert args[-2:] == ['--wait=false', '--ignore-not-found=true'], args
    if os.environ.get('TEST_FAIL') == 'delete':
        sys.exit(1)
else:
    sys.exit('unexpected kubectl invocation: ' + repr(args))
""")
            kubectl.chmod(0o755)
            env = dict(os.environ, PATH=f"{temp}:{os.environ['PATH']}", TEST_ROOT=str(temp),
                       CLEANUP_NAMESPACES=self.namespaces if allowlist is None else allowlist, TEST_FAIL=fail)
            script = self.containers[cleaner]["command"][2]
            # bash is available locally; the image's /bin/sh already supports pipefail.
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            calls_file = temp / "calls.jsonl"
            calls = [json.loads(line) for line in calls_file.read_text().splitlines()] if calls_file.exists() else []
            deletions = [(args[4], args[2]) for args in calls if args[0] == "delete"]
            return result, calls, deletions

    def test_allowlist_matches_delete_rolebindings_and_is_shared(self):
        docs = yaml_documents(ROOT / "infrastructure/gcp/pod-cleaner-rbac/rbac-pod-delete.yaml")
        namespaces = {doc["metadata"]["namespace"] for doc in docs if doc["kind"] == "RoleBinding"}
        self.assertEqual(set(self.namespaces.split()), namespaces)
        self.assertNotIn("infra", namespaces)
        for container in self.containers.values():
            env = next(item for item in container["env"] if item["name"] == "CLEANUP_NAMESPACES")
            self.assertEqual(env["valueFrom"]["configMapKeyRef"],
                             {"name": "pod-cleaner-config", "key": "CLEANUP_NAMESPACES"})

    def test_oom_skips_recovered_completed_unauthorized_and_missing_status(self):
        current_oom = pod("current-oom", phase="Failed")
        current_oom["status"]["containerStatuses"][0] = {"state": {"terminated": {"reason": "OOMKilled"}}}
        multiple = pod("multiple")
        multiple["status"]["containerStatuses"] *= 2
        result, _, deleted = self.run_cleaner("oom", [
            pod("recovered", ready=True), pod("completed", phase="Succeeded"),
            pod("protected", namespace="infra"), pod("system", namespace="kube-system"),
            {"metadata": {"name": "pending", "namespace": "apps"}, "status": {}},
            pod("crashloop"), current_oom, multiple,
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, [("apps", "crashloop"), ("apps", "current-oom"), ("apps", "multiple")])

    def test_notready_requires_allowed_namespace_age_and_ready_container(self):
        candidate = pod("stuck")
        candidate["status"]["containerStatuses"] = [{"ready": True}, {"ready": True}, {"ready": False}]
        protected = copy.deepcopy(candidate)
        protected["metadata"].update(name="protected", namespace="infra")
        recent = copy.deepcopy(candidate)
        recent["metadata"].update(name="recent", creationTimestamp="2099-01-01T00:00:00Z")
        result, _, deleted = self.run_cleaner("notready", [
            candidate, protected, recent, pod("healthy", ready=True), pod("no-ready-container"),
            {"metadata": {"name": "pending", "namespace": "apps"}, "status": {}},
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deleted, [("apps", "stuck")])

    def test_missing_allowlist_fails_before_kubectl(self):
        for cleaner in self.containers:
            with self.subTest(cleaner=cleaner):
                result, calls, _ = self.run_cleaner(cleaner, [], allowlist="")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])

    def test_api_failures_still_fail_job(self):
        candidate = pod("stuck")
        candidate["status"]["containerStatuses"].append({"ready": True})
        for cleaner in self.containers:
            for failure in ("get", "delete"):
                with self.subTest(cleaner=cleaner, failure=failure):
                    result, _, _ = self.run_cleaner(cleaner, [candidate], fail=failure)
                    self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
