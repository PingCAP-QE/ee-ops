"""Check Jenkins installer resources in the actual Flux values bundle."""
import base64
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path("apps/tencentcloud/jenkins/release")


def yaml_json(data):
    return json.loads(subprocess.check_output(["yq", "eval", "-j", ".", "-"], input=data))


class JenkinsInitTest(unittest.TestCase):
    def test_init_budget(self):
        out = subprocess.check_output(["kustomize", "build", ROOT])
        objects = [yaml_json(doc) for doc in out.split(b"\n---\n") if doc.strip()]
        secret, = [x for x in objects if x["kind"] == "Secret" and
                   x["metadata"]["name"].startswith("jenkins-release-values-")]
        for name, env, cpu, request, limit in (
            ("jenkins-staging", "staging", "500m", "1", "2"),
            ("jenkins", "prod", None, "4", "8"),
        ):
            hr, = [x["spec"] for x in objects if x["kind"] == "HelmRelease" and
                   x["metadata"]["name"] == name]
            inline = hr["values"]["controller"]
            matches = []
            for ref in hr["valuesFrom"]:
                self.assertEqual(ref["name"], secret["metadata"]["name"])
                data = base64.b64decode(secret["data"][ref["valuesKey"]])
                controller = yaml_json(data).get("controller", {})
                self.assertNotIn("initContainerResources", controller)
                if "resources" in controller:
                    matches.append((ref["valuesKey"], controller))
            (key, cfg), = matches
            self.assertEqual(key, env + "-values1.yaml")
            if env == "prod":
                self.assertNotIn("initContainerResources", inline)
                continue
            init = inline["initContainerResources"]
            main = cfg["resources"]
            for field, main_cpu, init_cpu in (("requests", request, cpu), ("limits", limit, "2")):
                self.assertEqual(main[field]["cpu"], main_cpu)
                self.assertEqual(init[field], {"cpu": init_cpu, "memory": main[field]["memory"]})
