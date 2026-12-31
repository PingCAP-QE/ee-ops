"""Check Jenkins controller and installer resources in the actual Flux values bundle."""
import base64
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path("apps/tencentcloud/jenkins/release")


def yaml_json(data):
    return json.loads(subprocess.check_output(["yq", "eval", "-j", ".", "-"], input=data))


class JenkinsInitTest(unittest.TestCase):
    def test_controller_and_init_budgets(self):
        out = subprocess.check_output(["kustomize", "build", ROOT])
        objects = [yaml_json(doc) for doc in out.split(b"\n---\n") if doc.strip()]
        secret, = [x for x in objects if x["kind"] == "Secret" and
                   x["metadata"]["name"].startswith("jenkins-release-values-")]
        for name, env, request, limit, memory, ceiling in (
            ("jenkins-staging", "staging", "1", "2", "4Gi", "4Gi"),
            ("jenkins", "prod", "4", "12", "16Gi", "22Gi"),
        ):
            hr, = [x["spec"] for x in objects if x["kind"] == "HelmRelease" and
                   x["metadata"]["name"] == name]
            inline = hr["values"]["controller"]
            self.assertNotIn("resources", inline)
            matches = []
            for ref in hr["valuesFrom"]:
                self.assertEqual(ref["name"], secret["metadata"]["name"])
                data = base64.b64decode(secret["data"][ref["valuesKey"]])
                controller = yaml_json(data).get("controller", {})
                if ref["valuesKey"] != "prod-values1.yaml":
                    self.assertNotIn("initContainerResources", controller)
                if "resources" in controller:
                    matches.append((ref["valuesKey"], controller))
            (key, cfg), = matches
            self.assertEqual(key, env + "-values1.yaml")
            if env == "prod":
                self.assertNotIn("initContainerResources", inline)
                init = cfg["initContainerResources"]
            else:
                init = inline["initContainerResources"]
            for field, main_cpu, init_cpu, ram in (("requests", request, "500m", memory),
                                                   ("limits", limit, "2", ceiling)):
                self.assertEqual(cfg["resources"][field], {"cpu": main_cpu, "memory": ram})
                self.assertEqual(init[field], {"cpu": init_cpu, "memory": ram})
