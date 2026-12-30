"""Contracts for plain YAML + yq merging; no production credentials."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
PARTS = ROOT / "apps/tencentcloud/zot/config"
SCRIPT = PARTS / "merge-config.sh"
CONFIG_PARTS = ("base.yaml", "bearer-oidc.yaml", "access-control.yaml", "sync.yaml")


class Prod2MirrorTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / "apps/prod2/zot/pre/external-secrets.yaml"
        template = subprocess.check_output(
            [os.environ.get("YQ_BINARY", "yq"),
             'select(.metadata.name == "zot-mirror-allowlist") | .spec.target.template.data."config.json"',
             str(path)],
            text=True,
        )
        self.config = json.loads(template)

    def test_ks3_uses_multipart_copy_for_small_indexes(self):
        # KS3 rejects ordinary CopyObject when the destination already exists.
        driver = self.config["storage"]["storageDriver"]
        self.assertEqual(driver["name"], "s3")
        threshold = driver["multipartcopythresholdsize"]
        self.assertIs(type(threshold), int)
        self.assertEqual(threshold, 0)

    def test_anonymous_reads_only_for_approved_mirrors(self):
        # Mixed policies can trigger a Basic challenge on Docker's /v2/ ping.
        config = self.config
        self.assertNotIn("auth", config["http"])
        self.assertEqual(config["http"]["accessControl"], {
            "repositories": {f"mirrors/{name}/**": {"anonymousPolicy": ["read"]}
                             for name in ("hub", "tidbx")},
        })
        sync = config["extensions"]["sync"]
        self.assertTrue(sync["enable"])
        self.assertEqual(sync["credentialsFile"], "/secret/sync_auth.json")
        registry, = sync["registries"]
        self.assertTrue(registry["onDemand"])
        self.assertTrue(registry["tlsVerify"])
        self.assertEqual(registry["urls"], ["https://us-docker.pkg.dev"])
        self.assertCountEqual(registry["content"], [
            {"prefix": f"/pingcap-testing-account/{name}/**",
             "destination": f"/mirrors/{name}", "stripPrefix": True}
            for name in ("hub", "tidbx")])

    def test_mounts_scoped_config_on_rollout(self):
        release = ROOT / "apps/prod2/zot/release.yaml"
        volumes = json.loads(subprocess.check_output(
            [os.environ.get("YQ_BINARY", "yq"), "-o=json", ".spec.values.extraVolumes", str(release)],
            text=True))
        self.assertIn({"name": "zot-config", "secret": {"secretName": "zot-mirror-allowlist"}}, volumes)

    def test_redis_mirror_retains_upstream_digest(self):
        release = ROOT / "apps/tencentcloud/zot/pre/redis-release.yaml"
        spec = json.loads(subprocess.check_output(
            [os.environ.get("YQ_BINARY", "yq"), "-o=json", ".spec", str(release)], text=True))
        values = spec["values"]
        self.assertFalse(values["global"].get("security", {}).get("allowInsecureImages"))
        self.assertRegex(values["image"]["digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(spec["postRenderers"], [{"kustomize": {"images": [{
            "name": "registry-1.docker.io/bitnami/redis",
            "newName": "mirror.ccs.tencentyun.com/bitnami/redis",
        }]}}])


class YamlMergeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert SCRIPT.is_file(), "YAML merge script is not implemented"
        cls.yq = os.environ.get("YQ_BINARY", "yq")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zot-yaml-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inputs, self.output = self.root / "inputs", self.root / "output"
        self.inputs.mkdir()
        (self.inputs / "projects.yaml").write_text("http: {accessControl: {repositories: {}}}")
        self.output.mkdir()
        for name in CONFIG_PARTS:
            shutil.copyfile(PARTS / name, self.inputs / name)
        self.values = {
            "region": "test-region", "bucket": "test-bucket",
            "accessKey": "test-access-key", "accessSecret": "test-access-secret",
            "redisPassword": "test-redis-password", "clientId": "test-client-id",
            "clientSecret": "test-client-secret",
        }
        for key, value in self.values.items():
            (self.inputs / key).write_text(value)
        self.validator = self.root / "verify"
        self.validator.write_text(
            '#!/bin/sh\n'
            '[ "$1" = verify ] && [ -s "$2" ] || exit 2\n'
            'printf "called\\n" >> "$VERIFY_CALLS"\n'
            '[ "${VERIFY_REJECT:-0}" = 0 ] || exit 17\n'
        )
        self.validator.chmod(0o700)
        self.env = {
            **os.environ, "YQ_BINARY": self.yq, "ZOT_BINARY": str(self.validator),
            "INPUT_DIR": str(self.inputs), "OUTPUT_DIR": str(self.output),
            "VERIFY_CALLS": str(self.root / "calls"), "SH_BINARY": "/bin/sh",
        }

    def read_yaml(self, path):
        result = subprocess.run([self.yq, "-o=json", ".", str(path)],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def write_yaml(self, path, value):
        result = subprocess.run([self.yq, "-P", ".", "-"], input=json.dumps(value),
                                capture_output=True, text=True, check=True)
        path.write_text(result.stdout)

    def merge(self, success=True):
        result = subprocess.run(["/bin/sh", str(SCRIPT), "--once"], env=self.env,
                                capture_output=True, text=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return self.read_yaml(self.output / "config.yaml")
        self.assertNotEqual(result.returncode, 0)
        for value in self.values.values():
            self.assertNotIn(value, result.stdout + result.stderr)

    def test_baseline_semantics_and_plain_yaml(self):
        config = self.merge()
        registries = config["extensions"]["sync"]["registries"]
        registry, = [entry for entry in registries if "https://us-docker.pkg.dev" in entry["urls"]]
        hotfix, = [entry for entry in registry["content"]
                   if entry["prefix"] == "/pingcap-testing-account/hotfix/**"]
        self.assertEqual(hotfix, {
            "prefix": "/pingcap-testing-account/hotfix/**",
            "destination": "/mirrors/hotfix",
            "stripPrefix": True,
        })
        registry["content"].remove(hotfix)
        # Check the intended auth changes before comparing the remaining
        # configuration with the baseline.
        auth = config["http"]["auth"]
        provider, = auth.pop("bearer")["oidc"]
        self.assertEqual(provider["issuer"], "https://token.actions.githubusercontent.com")
        source, = self.read_yaml(self.inputs / "bearer-oidc.yaml")["http"]["auth"]["bearer"]["oidc"]
        self.assertTrue(provider == source, "merged OIDC provider differs from its source")
        self.assertTrue(provider["audiences"] and all(a.startswith("https://") for a in provider["audiences"]))
        claims = provider["claimMapping"]
        variables = {entry["name"]: entry["expression"] for entry in claims["variables"]}
        self.assertEqual(variables["repoKey"],
                         "claims.repository_owner_id + ':' + claims.repository_id + ':' + claims.repository")
        allowed_repos = json.loads(variables["allowedRepos"])
        # Pin the required main-branch grant without publishing repository identifiers in tests.
        required = "9b48c392b520d7954e986b47396d0396a7a7cfb9565fcbd72d11f332ca8a6f66"
        self.assertTrue(any(hashlib.sha256(key.encode()).hexdigest() == required and "refs/heads/main" in refs
                            for key, refs in allowed_repos.items()))
        self.assertEqual(claims["username"], "'github-actions:' + claims.repository")
        # Keep the exact audience and mapped group pinned without logging their values.
        identity = json.dumps([provider["audiences"], claims["groups"]])
        self.assertEqual(hashlib.sha256(identity.encode()).hexdigest(),
                         "6ba6cbf6fd823e36dbc151469ada5c22ea3f2e20a345ab25dc71e6665aabd0e5")
        self.assertEqual(auth["openid"]["providers"]["google"].pop("claimMapping"), {"groups": "hd"})
        acl = config["http"]["accessControl"]
        self.assertEqual(acl["repositories"].pop("projects/**"), {"policies": []})
        domain, = acl["repositories"]["ttl-1h/**"]["policies"][0]["groups"]
        for ttl in ("1h", "1d", "1w"):
            key = f"ttl-{ttl}/**"
            self.assertEqual(acl["repositories"][key], {
                "policies": [{"groups": [domain], "actions": ["read", "create"]}],
            })
            acl["repositories"][key] = {"anonymousPolicy": [], "defaultPolicy": ["read", "create"]}
        personal = acl["repositories"]["personal/**"]
        self.assertEqual(len(personal["policies"]), 2)
        self.assertEqual(personal["policies"].pop(),
                         {"groups": [domain, "pullers", "pushers"], "actions": ["read"]})
        self.assertNotIn("defaultPolicy", personal)
        owner_policy, = personal["policies"]
        self.assertNotIn("users", owner_policy)
        self.assertEqual(owner_policy.pop("groups"), [domain])
        owner_policy["users"] = [f"alice@{domain}"]
        personal.update(anonymousPolicy=[], defaultPolicy=["read"])
        general = acl["repositories"]["**"]
        groups, workload = general["policies"][-2:]
        self.assertEqual(groups, {"groups": [domain], "actions": ["read"]})
        workflow_group, = workload["groups"]
        self.assertTrue(claims["groups"] == f"['{workflow_group}']")
        self.assertEqual(workload["actions"], ["read"])
        self.assertEqual(workload["conditions"][0]["expression"],
                         "has(req.claims.iss) && req.claims.iss == 'https://token.actions.githubusercontent.com'")
        self.assertNotIn("defaultPolicy", general)
        del general["policies"][-2:]
        general.update(anonymousPolicy=[], defaultPolicy=["read"])
        canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
        self.assertEqual(hashlib.sha256(canonical.encode()).hexdigest(),
                         "cbfd50961c0a1469aae65b8bccef339f872261f27490be112beaf59fea146703")
        for name in CONFIG_PARTS:
            source = (self.inputs / name).read_text()
            self.assertNotIn("{{", source)
            self.assertNotIn("$input", source)
            self.assertFalse(source.lstrip().startswith("{"))
        self.assertEqual((self.output / "config.yaml").stat().st_mode & 0o777, 0o600)

    def test_independent_parts(self):
        baseline = self.merge()
        cases = [
            ("base", ("log", "level"), "debug", ("log",)),
            ("bearer-oidc", ("http", "auth", "bearer", "oidc", 0, "audiences"),
             ["test-audience"], ("http", "auth", "bearer")),
            ("access-control", ("http", "accessControl", "adminPolicy", "users"),
             ["test-admin"], ("http", "accessControl")),
            ("sync", ("extensions", "sync", "downloadDir"), "/tmp/test-sync",
             ("extensions", "sync")),
        ]
        for name, path, value, changed_root in cases:
            with self.subTest(source=name):
                source = self.inputs / (name + ".yaml")
                before = source.read_text()
                part = self.read_yaml(source)
                node = part
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                self.write_yaml(source, part)
                actual, expected = self.merge(), copy.deepcopy(baseline)
                left, right = actual, expected
                for key in changed_root[:-1]:
                    left, right = left[key], right[key]
                self.assertNotEqual(left[changed_root[-1]], right[changed_root[-1]])
                del left[changed_root[-1]], right[changed_root[-1]]
                self.assertEqual(actual, expected)
                source.write_text(before)

    def test_unchanged_does_not_republish_or_reverify(self):
        self.merge()
        path = self.output / "config.yaml"
        before = path.stat()
        self.merge()
        after = path.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns),
                         (after.st_ino, after.st_mtime_ns))
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["called"])

    def test_validator_rejection_preserves_previous_output(self):
        self.merge()
        before = (self.output / "config.yaml").read_bytes()
        path = self.inputs / "base.yaml"
        part = self.read_yaml(path)
        part["log"]["level"] = "debug"
        self.write_yaml(path, part)
        self.env["VERIFY_REJECT"] = "1"
        self.merge(success=False)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["config.yaml"])

    def test_missing_input_never_creates_output(self):
        for name in (*self.values, *CONFIG_PARTS):
            with self.subTest(input=name):
                path = self.inputs / name
                value = path.read_bytes()
                path.unlink()
                self.merge(success=False)
                self.assertFalse((self.output / "config.yaml").exists())
                path.write_bytes(value)

    def test_duplicate_keys_and_ownership_conflicts(self):
        path = self.inputs / "base.yaml"
        before = path.read_text()
        for suffix in ("\nhttp: {}\n", "\nhttp:\n  accessControl: {}\n"):
            path.write_text(before + suffix)
            self.merge(success=False)
        path.write_text(before)
        for name, mutation in [
            ("base", lambda p: p["http"].update(accessControl={})),
            ("base", lambda p: p["http"]["auth"].update(bearer={})),
            ("bearer-oidc", lambda p: p["http"]["auth"].update(openid={})),
            ("base", lambda p: p["storage"]["storageDriver"].update(secretkey="forbidden")),
            ("access-control", lambda p: p.update(storage={})),
            ("sync", lambda p: p["extensions"].update(ui={})),
        ]:
            with self.subTest(source=name):
                target = self.inputs / (name + ".yaml")
                old = target.read_text()
                value = self.read_yaml(target)
                mutation(value)
                self.write_yaml(target, value)
                self.merge(success=False)
                target.write_text(old)

    def test_multiple_documents_and_invalid_yaml(self):
        path = self.inputs / "base.yaml"
        before = path.read_text()
        for suffix in ("\n---\n{}\n", "\nmalformed: [\n",
                       "\nnested:\n  key: one\n  key: two\n"):
            with self.subTest(suffix=suffix):
                path.write_text(before + suffix)
                self.merge(success=False)
                self.assertFalse((self.output / "config.yaml").exists())

    def test_older_personal_acl_does_not_replace_the_current_config(self):
        self.merge()
        before = (self.output / "config.yaml").read_bytes()
        path = self.inputs / "access-control.yaml"
        acl = self.read_yaml(path)
        owner_policy = acl["http"]["accessControl"]["repositories"]["personal/**"]["policies"][0]
        owner_policy.pop("groups")
        owner_policy["users"] = []
        self.write_yaml(path, acl)
        self.merge(success=False)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)

    def test_empty_required_value(self):
        self.merge()
        before = (self.output / "config.yaml").read_bytes()
        for name in self.values:
            with self.subTest(empty_input=name):
                target = self.inputs / name
                old = target.read_bytes()
                target.write_text("")
                self.merge(success=False)
                self.assertEqual((self.output / "config.yaml").read_bytes(), before)
                target.write_bytes(old)

    def test_projects(self):
        self.merge()
        path = self.inputs / "projects.yaml"
        rule = {"anonymousPolicy": [], "policies": [{"users": ["a@example.org"], "actions": ["read"]}]}
        repos = {"projects/demo/**": rule}
        doc = {"http": {"accessControl": {"repositories": repos}}}
        self.write_yaml(path, doc)
        result = self.merge()["http"]["accessControl"]["repositories"]
        self.assertEqual(result["projects/demo/**"], rule)
        del result["projects/demo/**"]
        self.assertEqual(result, self.read_yaml(PARTS / "access-control.yaml")["http"]["accessControl"]["repositories"])
        repos["projects/public/**"] = {"policies": [], "anonymousPolicy": ["read"], "defaultPolicy": ["read"]}
        repos["projects/demo/child/**"] = {"policies": [], "anonymousPolicy": []}
        repos["projects/retired/**"] = {"policies": []}
        repos["legacy/**"] = {"policies": []}
        self.write_yaml(path, doc)
        merged = self.merge()["http"]["accessControl"]["repositories"]
        for name, expected in repos.items():
            self.assertEqual(merged[name], expected)
        before = (self.output / "config.yaml").read_bytes()
        for invalid in ({"storage": {}}, {**doc, "http": {"accessControl": {"adminPolicy": {}}}},
                        *({"http": {"accessControl": {"repositories": {key: rule}}}}
                          for key in ("personal/**", "ttl-1h/**", "mirrors/**", "**", "a/b/**", "demo/**",
                                      "projects/**", "projects/UPPER/**", "projects/a//b/**",
                                      "projects/a/../b/**", "projects/*/**", "projects/a-/b/**"))):
            self.write_yaml(path, invalid)
            self.merge(success=False)
        rule["anonymousPolicy"] = ["create"]
        self.write_yaml(path, doc)
        self.merge(success=False)
        path.unlink()
        self.merge(success=False)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)

    def test_native_project_policies_pass_through_to_verification(self):
        path = self.inputs / "projects.yaml"
        github = {
            "expression": "has(req.claims.iss) && req.claims.iss == 'https://token.actions.githubusercontent.com'",
            "message": "A GitHub Actions OIDC token is required",
        }
        policies = [
            {"users": ["dev@example.org"], "actions": ["read", "create", "update"]},
            {"users": ["demo-bot"], "actions": ["read", "create", "update"]},
            {"groups": ["release-team"], "actions": ["read", "create", "update", "delete"]},
            {"groups": ["pullers"], "actions": ["read"]},
            {"groups": ["example.org"], "actions": ["read"]},
            {"groups": ["example-readers"], "actions": ["read"]},
            {"users": ["ci:example/demo"],
             "actions": ["read"], "conditions": [github]},
        ]
        repos = {
            "projects/demo/**": {"anonymousPolicy": [], "policies": policies},
            "projects/demo/child/**": {"anonymousPolicy": [], "policies": []},
            "projects/demo/old/**": {"policies": []},
            "legacy/**": {"policies": []},
        }
        doc = {"http": {"accessControl": {"repositories": repos}}}
        expected = self.merge()
        self.write_yaml(path, doc)
        expected["http"]["accessControl"]["repositories"].update(repos)
        self.assertEqual(self.merge(), expected)
        self.assertEqual(self.merge(), expected)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["called", "called"])

        # The verifier sees changed policies. A rejected update stays unpublished.
        before = (self.output / "config.yaml").read_bytes()
        github["expression"] = "invalid CEL("
        self.write_yaml(path, doc)
        self.env["VERIFY_REJECT"] = "1"
        self.merge(success=False)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["called"] * 3)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)

        # A retired prefix must never accept a member without becoming active.
        self.env["VERIFY_REJECT"] = "0"
        repos["projects/demo/old/**"]["policies"] = [policies[1]]
        self.write_yaml(path, doc)
        self.merge(success=False)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)

    def test_project_namespace_has_one_owner(self):
        self.merge()
        before = (self.output / "config.yaml").read_bytes()
        path = self.inputs / "access-control.yaml"
        original = self.read_yaml(path)
        for key in ("projects/demo/**", "projects/demo/child/**", "projects/*/**"):
            with self.subTest(static_key=key):
                part = copy.deepcopy(original)
                part["http"]["accessControl"]["repositories"][key] = {"policies": []}
                self.write_yaml(path, part)
                self.merge(success=False)
                self.assertEqual((self.output / "config.yaml").read_bytes(), before)
        self.write_yaml(path, original)
        legacy = {"http": {"accessControl": {"repositories": {"conflict/**": {"policies": []}}}}}
        self.write_yaml(self.inputs / "projects.yaml", legacy)
        original["http"]["accessControl"]["repositories"]["conflict/locked/**"] = {"policies": []}
        self.write_yaml(path, original)
        self.merge(success=False)
        self.assertEqual((self.output / "config.yaml").read_bytes(), before)

    def test_deployment_wiring(self):
        release = self.read_yaml(ROOT / "apps/tencentcloud/zot/release.yaml")
        values = release["spec"]["values"]
        digest = values["image"]["tag"].split("@")[1]
        init = values["initContainers"]
        self.assertEqual([c["name"] for c in init],
                         ["config-busybox", "config-yq", "config-init"])
        bootstrap = init[-1]
        self.assertEqual([c["name"] for c in values["extraContainers"]], ["config-merge"])
        sidecar = values["extraContainers"][0]
        self.assertEqual(bootstrap["command"], ["/tools/busybox", "sh", "-ec"])
        self.assertIn("/tools/sh /config/merge-config.sh --once", bootstrap["args"][0])
        self.assertIn('.http.auth.openid.providers.google.claimMapping.groups == "hd"',
                      bootstrap["args"][0])
        self.assertIn('any_c(. == "https://token.actions.githubusercontent.com")',
                      bootstrap["args"][0])
        self.assertEqual(sidecar["command"],
                         ["/tools/busybox", "sh", "/config/merge-config.sh", "--watch"])
        for container in (bootstrap, sidecar):
            self.assertNotIn("restartPolicy", container)
            self.assertNotIn("startupProbe", container)
            self.assertEqual(container["image"].split("@")[1], digest)
        for field in ("env", "volumeMounts", "securityContext", "resources"):
            self.assertEqual(bootstrap[field], sidecar[field])
        self.assertEqual(values["extraArgs"], ["serve", "/run/zot/config.yaml"])
        self.assertEqual(sidecar["readinessProbe"]["exec"]["command"],
                          ["/tools/test", "-s", "/run/zot/config.yaml"])
        self.assertTrue(all("@sha256:" in c["image"] for c in init + values["extraContainers"]))
        for container in init[:-1]:
            self.assertEqual([v["name"] for v in container["volumeMounts"]], ["config-tools"])
        mounts = values["extraVolumeMounts"]
        self.assertEqual(mounts, [{"name": "runtime-config", "mountPath": "/run/zot", "readOnly": True}])
        volumes = {v["name"]: v for v in values["extraVolumes"]}
        self.assertEqual(volumes["runtime-config"]["emptyDir"]["medium"], "Memory")
        sources = volumes["config-inputs"]["projected"]["sources"]
        self.assertIn({"secret": {"name": "zot-config-inputs"}}, sources)
        self.assertIn({"configMap": {"name": "zot-projects", "items": [
            {"key": "projects.yaml", "path": "projects.yaml"}]}}, sources)
        self.assertIn("automountServiceAccountToken", release["spec"]["postRenderers"][0]["kustomize"]["patches"][0]["patch"])
        external = self.read_yaml(ROOT / "apps/tencentcloud/zot/pre/inputs-secret.yaml")
        self.assertNotIn("template", external["spec"]["target"])
        self.assertEqual({d["secretKey"] for d in external["spec"]["data"]}, set(self.values))

    def test_legacy_full_config_external_secrets_are_removed(self):
        external = (ROOT / "apps/tencentcloud/zot/pre/external-secrets.yaml").read_text()
        self.assertIn("name: zot-secret", external)
        self.assertNotIn("name: zot-config-secrets", external)
        self.assertNotIn("name: zot-config\n", external)
        self.assertNotIn("config.json:", external)

    def test_merge_script_is_not_post_build_substituted(self):
        kustomization = self.read_yaml(PARTS / "kustomization.yaml")
        generators = {g["name"]: g for g in kustomization["configMapGenerator"]}
        annotations = generators["zot-config-merge"]["options"]["annotations"]
        self.assertEqual(
            annotations.get("kustomize.toolkit.fluxcd.io/substitute"), "disabled",
            "Flux post-build substitution must stay disabled for the merge script: "
            "envsubst resolves the script's POSIX ${VAR:-default} expansions, e.g. "
            '${1:---watch} is written as the literal --watch, so the init container\'s '
            "--once is ignored and the script recurses instead of finishing.",
        )

    def test_secret_characters_are_not_templates_or_yaml_syntax(self):
        value = 'test- "\\\n\t&%/+?@ {{ no-template }}'
        for key in ("accessSecret", "clientSecret", "redisPassword"):
            (self.inputs / key).write_text(value)
        config = self.merge()
        self.assertEqual(config["storage"]["storageDriver"]["secretkey"], value)
        self.assertEqual(config["http"]["auth"]["openid"]["providers"]["google"]["clientsecret"], value)
        self.assertEqual(unquote(urlsplit(config["storage"]["cacheDriver"]["url"]).password), value)

    def test_projected_directory_replacement_is_observed(self):
        revision = self.root / "revision-1"
        self.inputs.rename(revision)
        self.inputs.mkdir()
        (self.inputs / "projects.yaml").write_text("http: {accessControl: {repositories: {}}}")
        (self.inputs / "..data").symlink_to(revision, target_is_directory=True)
        first = self.merge()
        second = self.root / "revision-2"
        shutil.copytree(revision, second)
        part = self.read_yaml(second / "base.yaml")
        part["log"]["level"] = "debug"
        self.write_yaml(second / "base.yaml", part)
        (self.inputs / "..next").symlink_to(second, target_is_directory=True)
        os.replace(self.inputs / "..next", self.inputs / "..data")
        updated = self.merge()
        self.assertEqual(first["log"]["level"], "info")
        self.assertEqual(updated["log"]["level"], "debug")


if __name__ == "__main__":
    unittest.main()
