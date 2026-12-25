"""Check the trusted ingress and authzd contract for TiBuild scenario paths."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIBUILD = ROOT / "apps/gcp/tibuild/v2"
PUBLIC = "/tibuild/api/v2/builds"
INTERNAL = "/api/v2/builds"
BROWSER_BACKEND = "tibuild-v2-browser-builds"
MACHINE_BACKEND = "v2-tibuild-v2"


def load(path, kind):
    rendered = subprocess.check_output(["yq", "eval", "--no-doc", "-j", "-I=0", ".", str(path)], text=True)
    obj, = [obj for obj in map(json.loads, rendered.splitlines()) if obj["kind"] == kind]
    return obj


def check_route(route, scenario, method, backend, port, machine):
    match, = route["matches"]
    assert match["method"] == method
    assert match["path"] == {"type": "PathPrefix", "value": f"{PUBLIC}/{scenario}"}
    headers = [{"name": "Authorization", "type": "RegularExpression", "value": "^Bearer .+$"}] if machine else []
    assert match.get("headers", []) == headers
    assert route["backendRefs"] == [{"name": backend, "port": port}]
    expected_remove = {"Cookie"} if machine else {"X-User-Id", "X-User-Email", "X-User-Name", "Cookie"}
    filters = {f["type"]: f for f in route["filters"]}
    assert len(filters) == len(route["filters"]) == 3
    assert filters["URLRewrite"]["urlRewrite"]["path"] == {
        "type": "ReplacePrefixMatch", "replacePrefixMatch": f"{INTERNAL}/{scenario}",
    }
    assert set(filters["RequestHeaderModifier"]["requestHeaderModifier"]["remove"]) == expected_remove
    assert filters["ResponseHeaderModifier"]["responseHeaderModifier"]["remove"] == ["Set-Cookie"]


def check():
    path = TIBUILD / "scenario-browser.yaml"
    def scenario_routes(obj):
        return {(route["matches"][0]["method"], route["matches"][0]["path"]["value"]): route
                for route in obj["spec"]["rules"]
                if route["matches"][0]["path"]["value"].startswith(PUBLIC + "/")}

    browser = scenario_routes(load(path, "HTTPRoute"))
    machine = scenario_routes(load(TIBUILD / "machine-access.yaml", "HTTPRoute"))
    entries = {(method, f"{PUBLIC}/{scenario}")
               for scenario, method in (("dev", "POST"), ("gsa", "POST"), ("hotfix", "POST"), ("gsa", "GET"),
                                        ("refresh", "POST"), ("refresh", "GET"))}
    assert set(browser) == set(machine) == entries
    for method, url in entries:
        scenario = url.rsplit("/", 1)[-1]
        same_service = scenario == "dev"
        check_route(browser[method, url], scenario, method,
                    MACHINE_BACKEND if same_service else BROWSER_BACKEND, 80 if same_service else 8081, False)
        check_route(machine[method, url], scenario, method, MACHINE_BACKEND, 80, True)

    service = load(path, "Service")
    policy = load(path, "NetworkPolicy")
    assert service["metadata"]["name"] == BROWSER_BACKEND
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
    assert {target["name"] for target in policy["targetRefs"]} == {MACHINE_BACKEND, BROWSER_BACKEND}
    rules = json.loads((ROOT / "apps/gcp/authzd/registry/registry-v1.json").read_text())["routes"]
    assert not any(rule["path"] == "/tibuild/api/v2/devbuilds/{id}/rerun" for rule in rules)
    for host in ("prow.tidb.net", "prow.pingcap.net"):
        machine_reruns = {r["path"]: r for r in rules if r["host"] == host
                          and r["route"] == "tibuild-v2-machine" and r["path"].endswith("/rerun")}
        assert set(machine_reruns) == {f"{PUBLIC}/{s}/{{id}}/rerun" for s in ("dev", "gsa", "hotfix")}
        for rule in machine_reruns.values():
            assert rule["method"] == "POST" and rule["mode"] == "enforce"
            assert rule["checks"] == [{"object": "capability:tibuild.devbuild.create", "relation": "create"}]

    scenario_rules = {(rule["route"], rule["method"], rule["path"]): rule for rule in rules
                      if rule["host"] == "prow.pingcap.net" and rule["path"].startswith(PUBLIC + "/")}
    # The POST prefix also routes reruns. Grant only these four operations.
    # Machine Bearer requests must fail closed as unregistered routes.
    refresh = {key: rule for key, rule in scenario_rules.items() if key[2].startswith(PUBLIC + "/refresh")}
    assert set(refresh) == {
        ("tibuild-v2-browser", method, PUBLIC + "/refresh" + suffix)
        for method, suffix in (("GET", ""), ("POST", ""), ("GET", "/{id}"), ("POST", "/{id}/rerun"))
    }
    for rule in refresh.values():
        assert rule["mode"] == "enforce"
        assert rule["checks"] == [{
            "object": "tibuild_scenario:refresh", "relation": "access",
            "principal_source": "google_workspace_email",
        }]

    for scenario in ("dev", "gsa", "hotfix"):
        for method, suffix in [("POST", ""), ("POST", "/{id}/rerun"), ("GET", ""), ("GET", "/{id}")]:
            path = f"{PUBLIC}/{scenario}{suffix}"
            relation = "create" if method == "POST" else "read"
            capability = {"object": f"capability:tibuild.devbuild.{relation}", "relation": relation}
            machine_rule = scenario_rules["tibuild-v2-machine", method, path]
            assert machine_rule["mode"] == "enforce" and machine_rule["checks"] == [capability]
            restricted = scenario == "gsa" or (scenario == "hotfix" and method == "POST")
            expected = ({"object": f"tibuild_scenario:{scenario}", "relation": "access",
                         "principal_source": "google_workspace_email"} if restricted else capability)
            browser_rule = scenario_rules["tibuild-v2-browser", method, path]
            assert browser_rule["checks"] == [expected]
            assert browser_rule["mode"] == ("enforce" if restricted or method == "POST" else "observe")


if __name__ == "__main__":
    check()
    print("PASS: TiBuild restricted browser paths require authzd and a Gateway-only backend")
