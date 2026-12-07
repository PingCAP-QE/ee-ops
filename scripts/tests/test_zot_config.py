"""No production credentials: composition, ownership and ESO-template contracts."""

import copy
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote_plus, unquote, urlsplit

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import generate_zot_config as generator  # noqa: E402


class ZotConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="zot-config-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.renderer = Path(cls.temp.name) / "render"
        subprocess.run(
            ["go", "build", "-o", str(cls.renderer),
             str(SCRIPTS / "tests/zot_template_renderer.go")],
            check=True, capture_output=True,
        )
        cls.parts = generator.load_parts(generator.SOURCE)
        cls.inputs = {
            "region": "test-region", "bucket": "test-bucket",
            "accessKey": "test-access-key", "accessSecret": "test-access-secret",
            "REDIS_PASSWORD": "test-redis-password",
            "client-id": "test-client-id", "client-secret": "test-client-secret",
            "personalUsers": '["alice@pingcap.com"]',
        }

    def render(self, parts=None, inputs=None, accepted=True):
        template = generator.compile_config(self.parts if parts is None else parts)
        path = Path(self.temp.name) / "config.tmpl"
        path.write_text(template)
        result = subprocess.run(
            [str(self.renderer), str(path)],
            input=json.dumps(self.inputs if inputs is None else inputs),
            text=True, capture_output=True,
        )
        if accepted:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("test-access-secret", result.stderr)
        # Validation runs before any output, so partial configs cannot be used.
        self.assertEqual(result.stdout, "")

    def test_baseline_equivalence(self):
        encoded = json.dumps(self.render(), sort_keys=True, separators=(",", ":"))
        self.assertEqual(hashlib.sha256(encoded.encode()).hexdigest(),
                         "cbfd50961c0a1469aae65b8bccef339f872261f27490be112beaf59fea146703")

    def test_independent_sources(self):
        baseline = self.render()
        changes = [
            ("base", lambda p: p["log"].update(level="debug"), ("log",)),
            ("access-control", lambda p: p["adminPolicy"]["users"].append("test-admin"),
             ("http", "accessControl")),
            ("sync", lambda p: p.update(downloadDir="/tmp/test-sync"),
             ("extensions", "sync")),
        ]
        for name, change, location in changes:
            with self.subTest(source=name):
                parts = copy.deepcopy(self.parts)
                change(parts[name])
                actual = self.render(parts)
                expected = copy.deepcopy(baseline)
                left, right = actual, expected
                for key in location[:-1]:
                    left, right = left[key], right[key]
                self.assertNotEqual(left[location[-1]], right[location[-1]])
                del left[location[-1]], right[location[-1]]
                self.assertEqual(actual, expected)

    def test_required_inputs(self):
        for key in self.inputs:
            for mode in ("missing", "empty"):
                with self.subTest(key=key, mode=mode):
                    inputs = self.inputs.copy()
                    if mode == "missing":
                        del inputs[key]
                    else:
                        inputs[key] = ""
                    self.render(inputs=inputs, accepted=False)

    def test_personal_users_shape(self):
        for value in ("null", "{}", "[42]", '[""]', "[invalid"):
            with self.subTest(value=value):
                self.render(inputs={**self.inputs, "personalUsers": value}, accepted=False)
        result = self.render(inputs={**self.inputs, "personalUsers": "[]"})
        users = result["http"]["accessControl"]["repositories"]["personal/**"]["policies"][0]["users"]
        self.assertEqual(users, [])

    def test_secret_escaping(self):
        secret = 'test- "\\\n\t&%/+?@'
        inputs = {**self.inputs, "accessSecret": secret, "client-secret": secret,
                  "REDIS_PASSWORD": secret}
        config = self.render(inputs=inputs)
        self.assertEqual(config["storage"]["storageDriver"]["secretkey"], secret)
        self.assertEqual(config["http"]["auth"]["openid"]["providers"]["google"]["clientsecret"], secret)
        self.assertIn("redis://:" + quote_plus(secret, safe="").replace("+", "%20") + "@",
                      config["storage"]["cacheDriver"]["url"])
        self.assertEqual(unquote(urlsplit(config["storage"]["cacheDriver"]["url"]).password), secret)

    def test_field_ownership_and_secret_bindings(self):
        for path, value in [
            (("base", "http", "accessControl"), {}),
            (("base", "extensions", "sync"), {}),
            (("base", "storage", "storageDriver", "secretkey"), "not-a-reference"),
            (("access-control", "storage"), {}),
        ]:
            with self.subTest(path=path):
                parts = copy.deepcopy(self.parts)
                node = parts
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                with self.assertRaises(ValueError):
                    generator.compile_config(parts)

    def test_rejects_template_injection_and_unknown_input(self):
        for value in ("{{ .accessSecret }}", {"$input": "unknown"}):
            parts = copy.deepcopy(self.parts)
            parts["base"]["log"]["level"] = value
            with self.assertRaises(ValueError):
                generator.compile_config(parts)

    def test_rejects_incomplete_and_invalid_shapes(self):
        invalid = []
        parts = copy.deepcopy(self.parts)
        del parts["sync"]
        invalid.append(parts)
        parts = copy.deepcopy(self.parts)
        parts["base"] = []
        invalid.append(parts)
        for path in (("base", "storage"), ("access-control", "groups"),
                     ("sync", "credentialsFile")):
            parts = copy.deepcopy(self.parts)
            del parts[path[0]][path[1]]
            invalid.append(parts)
        parts = copy.deepcopy(self.parts)
        parts["base"]["http"] = []
        invalid.append(parts)
        parts = copy.deepcopy(self.parts)
        parts["base"]["unowned"] = {}
        invalid.append(parts)
        for parts in invalid:
            with self.subTest(parts=list(parts)):
                with self.assertRaises(ValueError):
                    generator.compile_config(parts)

    def test_rejects_duplicate_invalid_and_missing_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for name, value in self.parts.items():
                (source / (name + ".json")).write_text(json.dumps(value))
            self.assertEqual(generator.load_parts(source), self.parts)
            for payload in ('{"http": {}, "http": {}}', "{invalid", "[]", '{"value": NaN}'):
                (source / "base.json").write_text(payload)
                with self.assertRaises(ValueError):
                    generator.load_parts(source)
            (source / "base.json").unlink()
            with self.assertRaises(ValueError):
                generator.load_parts(source)

    def test_generated_artifact_is_current_and_has_no_values(self):
        template = generator.compile_config(self.parts)
        self.assertEqual(template, generator.OUTPUT.read_text())
        for value in self.inputs.values():
            self.assertNotIn(value, template)

    def test_cli_checks_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            output = source / "generated.tmpl"
            for name, value in self.parts.items():
                (source / (name + ".json")).write_text(json.dumps(value))
            args = ["--source", str(source), "--output", str(output)]
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(generator.main(args + ["--check"]), 1)
                self.assertEqual(generator.main(args), 0)
                expected = output.read_text()
                self.assertEqual(generator.main(args + ["--check"]), 0)
                output.write_text("stale")
                self.assertEqual(generator.main(args + ["--check"]), 1)
                output.write_text(expected)
                (source / "base.json").write_text("{invalid")
                self.assertEqual(generator.main(args), 1)
                self.assertEqual(output.read_text(), expected)

    def test_deployment_wires_template_only_to_secret(self):
        built = subprocess.run(
            ["kustomize", "build", str(generator.OUTPUT.parent)],
            capture_output=True, text=True, check=True,
        ).stdout
        decoded = subprocess.run(
            ["yq", "ea", "-j", "-I=0", "-N", ".", "-"],
            input=built, capture_output=True, text=True, check=True,
        ).stdout
        objects = [json.loads(line) for line in decoded.splitlines() if line.strip()]
        cm = next(obj for obj in objects if obj["kind"] == "ConfigMap"
                  and obj["metadata"]["name"] == "zot-config-template")
        es = next(obj for obj in objects if obj["kind"] == "ExternalSecret"
                  and obj["metadata"]["name"] == "zot-config")
        self.assertEqual(cm["data"], {"config.json": generator.OUTPUT.read_text()})
        template = es["spec"]["target"]["template"]
        self.assertNotIn("data", template)
        self.assertEqual(template["mergePolicy"], "Replace")
        self.assertEqual(template["templateFrom"][0]["configMap"], {
            "name": cm["metadata"]["name"],
            "items": [{"key": "config.json", "templateAs": "Values"}],
        })


if __name__ == "__main__":
    unittest.main()
