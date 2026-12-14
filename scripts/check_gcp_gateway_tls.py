#!/usr/bin/env python3
"""Check the rendered credential-carrying GKE -> Envoy TLS path (yq v4 required)."""

import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parent.parent


def yaml_objects(paths):
    return json.loads(subprocess.check_output(
        ["yq", "eval-all", "--tojson", "-I=0", "[.]", *map(str, paths)], text=True
    ))


def render(path):
    manifests = subprocess.check_output(["kustomize", "build", str(ROOT / path)], text=True)
    return json.loads(subprocess.check_output(
        ["yq", "eval-all", "--tojson", "-I=0", "[.]", "-"], input=manifests, text=True
    ))


def require(condition, message):
    if not condition:
        raise SystemExit("FAIL: " + message)


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def check(objects, app_objects):
    def resource(kind, name):
        matches = [o for o in objects if o.get("kind") == kind and o["metadata"]["name"] == name]
        require(len(matches) == 1, f"expected one {kind}/{name}")
        return matches[0]["spec"]

    gateway = resource("Gateway", "eg-internal")
    listeners = {l["name"]: l for l in gateway["listeners"]}
    require(all(l["protocol"] == "HTTPS" for l in listeners.values()),
            "eg-internal must have no plaintext application listener")
    backend = listeners["gke-backend-https"]
    require("hostname" not in backend, "GKE backend must also accept health probes without SNI")
    require(backend["tls"]["mode"] == "Terminate", "backend must terminate TLS")
    certificate = resource("Certificate", "eg-internal-backend")
    require(backend["tls"]["certificateRefs"] == [{"name": certificate["secretName"]}],
            "listener must use the managed backend certificate")
    policy = resource("BackendTLSPolicy", "eg-internal-backend")
    require(policy["validation"]["hostname"] in certificate["dnsNames"],
            "GKE must verify a DNS SAN in the backend certificate")
    port = backend["port"]
    require(policy["targetRefs"] == [{"group": "", "kind": "Service", "name": "eg-internal",
                                       "sectionName": f"https-{port}"}],
            "certificate validation must target the GKE HTTPS Service port")
    service = resource("EnvoyProxy", "internal")["provider"]["kubernetes"]["envoyService"]
    ports = service["patch"]["value"]["spec"]["ports"]
    require(any(p["port"] == port and p.get("appProtocol") == "HTTPS" for p in ports),
            "GKE must use HTTPS, rather than infer HTTP from an unmarked Service port")
    refs = [b for rule in resource("HTTPRoute", "gke-to-envoy-route")["rules"]
            for b in rule["backendRefs"]]
    require(refs == [{"name": "eg-internal", "port": port}], "GKE must forward only to TLS")
    health = resource("HealthCheckPolicy", "eg-internal-health-check")["default"]["config"]
    require(health["type"] == "HTTPS" and health["httpsHealthCheck"] == {
        "portSpecification": "USE_SERVING_PORT", "requestPath": "/eg-healthz"},
        "health check must probe HTTPS on the serving port")
    require(resource("HTTPRoute", "eg-internal-healthz")["parentRefs"] == [
        {"name": "eg-internal", "sectionName": "gke-backend-https"}],
        "health endpoint must attach to the GKE TLS listener")
    bundle = resource("Bundle", "eg-internal-backend-ca")
    require(policy["validation"]["caCertificateRefs"] == [
        {"group": "", "kind": "ConfigMap", "name": "eg-internal-backend-ca"}],
        "GKE must validate against the distributed CA")
    require(bundle["target"]["configMap"]["key"] == "ca.crt" and
            bundle["target"]["namespaceSelector"]["matchLabels"] == {
                "kubernetes.io/metadata.name": "infra"}, "CA delivery must target infra")

    count = 0
    for obj in walk(app_objects):
        for parent in obj.get("parentRefs", []):
            if parent.get("name") != "eg-internal":
                continue
            count += 1
            eligible = [l for name, l in listeners.items()
                        if parent.get("sectionName", name) == name
                        and parent.get("port", l["port"]) == l["port"]]
            require(backend in eligible, "an application route cannot attach to the GKE TLS listener")
    require(count > 0, "application route discovery returned no consumers")
    print(f"PASS: authenticated backend TLS, HTTPS probes, no plaintext listener; {count} app route references")


if __name__ == "__main__":
    resources = render("infrastructure/gcp/gateways/config")
    resources += render("infrastructure/gcp/cert-manager/post")
    check(resources, yaml_objects(sorted((ROOT / "apps/gcp").rglob("*.yaml"))))
