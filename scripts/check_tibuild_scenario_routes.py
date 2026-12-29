"""Check the trusted ingress and authzd contract for TiBuild API paths."""

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIBUILD = ROOT / "apps/gcp/tibuild/v2"
PUBLIC = "/tibuild/api/v2/builds"
GATEWAY_BACKEND = "tibuild-v2-browser-builds"
BROWSER_ROUTE = "v2-tibuild-v2"


def load(path, kind):
    rendered = subprocess.check_output(["yq", "eval", "--no-doc", "-j", "-I=0", ".", str(path)], text=True)
    obj, = [obj for obj in map(json.loads, rendered.splitlines()) if obj["kind"] == kind]
    return obj


def check_route(route, api, method, machine):
    match, = route["matches"]
    assert match["method"] == method
    assert match["path"] == {"type": "PathPrefix", "value": f"/tibuild/api/v2/{api}"}
    headers = [{"name": "Authorization", "type": "RegularExpression", "value": "^Bearer .+$"}] if machine else []
    assert match.get("headers", []) == headers
    assert route["backendRefs"] == [{"name": GATEWAY_BACKEND, "port": 8081}]
    expected_remove = {"Cookie"} if machine else {"X-User-Id", "X-User-Email", "X-User-Name", "Cookie"}
    filters = {f["type"]: f for f in route["filters"]}
    assert len(filters) == len(route["filters"]) == 3
    assert filters["URLRewrite"]["urlRewrite"]["path"] == {
        "type": "ReplacePrefixMatch", "replacePrefixMatch": f"/api/v2/{api}",
    }
    assert set(filters["RequestHeaderModifier"]["requestHeaderModifier"]["remove"]) == expected_remove
    assert filters["ResponseHeaderModifier"]["responseHeaderModifier"]["remove"] == ["Set-Cookie"]


def parse_yaml(text):
    return json.loads(subprocess.check_output(["yq", "eval", "-j", ".", "-"], input=text, text=True))


def check_listeners():
    backend = {"name": GATEWAY_BACKEND, "port": 8081}
    for name in ("machine-access", "privileged-access", "scenario-browser"):
        route = load(TIBUILD / f"{name}.yaml", "HTTPRoute")
        for rule in route["spec"]["rules"]:
            assert rule["backendRefs"] == [backend], (name, rule)

    # The chart would otherwise send every generic browser rule to service.port.
    release = load(TIBUILD / "release.yaml", "HelmRelease")["spec"]
    assert release["values"].get("service", {}).get("port", 80) == 80
    patches = release["postRenderers"][0]["kustomize"]["patches"]
    by_kind = {p["target"]["kind"]: parse_yaml(p["patch"]) for p in patches
               if p["target"]["name"] == BROWSER_ROUTE}
    # The Gateway address alone must enable the separate trust domains.
    assert by_kind["Deployment"] == [
        {"op": "add", "path": "/spec/template/spec/containers/0/args/-", "value": "-gateway-build-addr=:8081"},
    ]
    assert by_kind["HTTPRoute"] == [
        {"op": "replace", "path": f"/spec/rules/{i}/backendRefs", "value": [dict(backend, weight=1)]}
        for i, _ in enumerate(release["values"]["httpRoute"]["rules"])
    ]
    machine = load(TIBUILD / "machine-access.yaml", "SecurityPolicy")["spec"]
    assert {r["name"] for r in machine["targetRefs"]} == {"tibuild-v2-machine", "tibuild-v2-privileged"}
    assert machine["extAuth"]["failOpen"] is False

    template = load(TIBUILD / "external-secret-config.yaml", "ExternalSecret")["spec"]["target"]["template"]
    config = template["data"]["config.yaml"]
    grants = parse_yaml(re.sub(r"\{\{[^}]+\}\}", "placeholder", config))["authorization"]
    assert grants["mode"] == "enforce" and "allow_principals" not in grants
    assert {sa: set(routes) for sa, routes in grants["allow_routes"].items()} == {
        "serviceaccount:chatops-lark:chatops-lark": {
            "POST /api/v2/builds/dev", "POST /api/v2/builds/hotfix", "POST /api/v2/hotfix/bump-tag-for-tidbx",
        },
        "serviceaccount:ee-cd:tibuild-publisher": {
            "GET /api/v2/publish/units/{id}", "POST /api/v2/publish/tiup/delivery-by-rules",
            "POST /api/v2/publish/images", "POST /api/v2/tidbcloud/sync-kernel-images",
            "POST /api/v2/tidbcloud/tidbx-component-image-builds",
        },
    }


def check_machine_grants():
    # Synthetic Google subjects. TCMS migrated to Dev, TiRelease still needs legacy access.
    tirelease, tcms = "111111111111111111111", "222222222222222222222"
    grants = json.loads(subprocess.check_output([
        "jq", "-n", "--arg", "tirelease", tirelease, "--arg", "tcms", tcms,
        "-f", str(ROOT / "scripts/tibuild_machine_grants.jq"),
    ]))
    expected = {
        tirelease: {
            "tibuild_scenario:dev", "tibuild_scenario:hotfix", "tibuild_scenario:gsa", "tibuild_legacy:devbuilds",
        },
        tcms: {"tibuild_scenario:dev"},
    }
    assert len(grants) == sum(map(len, expected.values())), grants
    for subject, objects in expected.items():
        for obj in objects:
            grant = {"user": f"workload:google/sub/{subject}", "relation": "machine_builder", "object": obj}
            assert grant in grants, grant


def check():
    check_listeners()
    path = TIBUILD / "scenario-browser.yaml"
    for machine, source in [(False, path), (True, TIBUILD / "machine-access.yaml")]:
        routes = load(source, "HTTPRoute")["spec"]["rules"]
        builds = [r for r in routes if r["matches"][0]["path"]["value"] == PUBLIC]
        assert len(builds) == 2
        for method in ("GET", "POST"):
            route, = [r for r in builds if r["matches"][0]["method"] == method]
            check_route(route, "builds", method, machine)
        if machine:
            legacy, = [r for r in routes if r["matches"][0]["path"]["value"] == "/tibuild/api/v2/devbuilds"
                       and r["matches"][0]["method"] == "GET"]
            check_route(legacy, "devbuilds", "GET", True)

    service = load(path, "Service")
    policy = load(path, "NetworkPolicy")
    assert service["metadata"]["name"] == GATEWAY_BACKEND
    assert service["spec"]["ports"] == [{"name": "http", "port": 8081, "targetPort": 8081}]
    assert policy["spec"]["podSelector"]["matchLabels"] == service["spec"]["selector"]
    assert policy["spec"]["ingress"] == [{
        "from": [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "infra"}},
            "podSelector": {"matchLabels": {
                "gateway.envoyproxy.io/owning-gateway-name": "eg-internal",
                "gateway.envoyproxy.io/owning-gateway-namespace": "infra",
            }},
        }],
        "ports": [{"protocol": "TCP", "port": 8081}],
    }]

    policy = load(TIBUILD / "security-policy.yaml", "SecurityPolicy")["spec"]
    assert policy["csrf"] == {} and policy["extAuth"]["failOpen"] is False
    assert {target["name"] for target in policy["targetRefs"]} == {BROWSER_ROUTE, GATEWAY_BACKEND}
    rules = json.loads((ROOT / "apps/gcp/authzd/registry/registry-v1.json").read_text())["routes"]
    assert not any(rule["path"] == "/tibuild/api/v2/devbuilds/{id}/rerun" for rule in rules)
    expected = {}
    for mode in ("machine", "browser"):
        route = "tibuild-v2-" + mode
        hosts = ["prow.pingcap.net", "prow.tidb.net"] if mode == "machine" else ["prow.pingcap.net"]
        for host in hosts:
            for scenario in ("dev", "gsa", "hotfix", "refresh"):
                check = {"object": f"tibuild_scenario:{scenario}", "relation": "access"}
                if mode == "browser" and scenario != "dev":
                    check["principal_source"] = "google_workspace_email"
                for method, suffix in [("GET", ""), ("GET", "/{id}"), ("POST", ""), ("POST", "/{id}/rerun")]:
                    expected[host, route, method, f"{PUBLIC}/{scenario}{suffix}"] = [check]
            if mode == "machine":
                for method, suffix in [("GET", ""), ("GET", "/{id}"), ("POST", "")]:
                    expected[host, route, method, "/tibuild/api/v2/devbuilds" + suffix] = [
                        {"object": "tibuild_legacy:devbuilds", "relation": "access"}
                    ]
    # Browser metadata uses the existing Workspace Dev grant. The separate
    # machine read capability is not granted to browser users.
    for host in ("prow.pingcap.net", "prow.tidb.net"):
        for method in ("GET", "HEAD", "OPTIONS"):
            for path in ("/api/v2/me", "/api/v2/devbuilds/capabilities", "/oauth2/callback", "/logout"):
                expected[host, "tibuild-v2-browser", method, "/tibuild" + path] = [
                    {"object": "tibuild_scenario:dev", "relation": "access"}
                ]
    for rule in rules:
        if rule["route"] in ("tibuild-v2-machine", "tibuild-v2-browser"):
            assert rule["mode"] == "enforce" and rule["checks"], rule["id"]
        if rule["route"] == "tibuild-v2-browser" or rule["path"].startswith(PUBLIC + "/") or rule["path"] in (
                "/tibuild/api/v2/devbuilds", "/tibuild/api/v2/devbuilds/{id}"):
            key = rule["host"], rule["route"], rule["method"], rule["path"]
            assert rule["mode"] == "enforce" and rule["checks"] == expected.pop(key), key
    assert not expected, expected


if __name__ == "__main__":
    check()
    check_machine_grants()
    print("PASS: TiBuild scenario routes and machine grants match the access policy")
