"""Validate GKE reader isolation and emit the reviewed per-secret IAM inputs."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "pingcap-testing-account"
POOL = f"principal://iam.googleapis.com/projects/890604261603/locations/global/workloadIdentityPools/{PROJECT}.svc.id.goog"
STORE = "ee-gcp-sm"


def readers(records, objects):
    accounts = {}
    stores = {}
    for obj in objects:
        name = obj["metadata"]["name"]
        if obj["kind"] == "ServiceAccount" and name.startswith("eso-"):
            accounts[name] = obj
        if obj["kind"] == "ClusterSecretStore" and name == STORE:
            raise ValueError("GKE must not expose the shared store")
        if obj["kind"] == "ClusterSecretStore" and name.startswith(STORE + "-"):
            stores[name] = obj["spec"]

    grants = set()
    namespaces = set()
    for row in records:
        if row["cluster"] != "gcp" or row["store_kind"] != "ClusterSecretStore":
            continue
        ns = row["namespace"]
        expected = STORE + "-" + ns
        if row["store_name"] != expected or row["find"] or row["source_override"] or not row["keys"]:
            raise ValueError(f"{ns}/{row['name']}: expected explicit keys on {expected}")
        namespaces.add(ns)
        for key in row["keys"]:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
                raise ValueError(f"{ns}/{row['name']}: expected a local secret ID")
            grants.add((ns, key))

    if not grants or set(accounts) != {"eso-" + ns for ns in namespaces} or set(stores) != {
        STORE + "-" + ns for ns in namespaces
    }:
        raise ValueError("GKE consumers, accounts and stores must match one to one")
    for ns in namespaces:
        name = "eso-" + ns
        sa = accounts[name]
        if (sa["metadata"].get("namespace") != "infra" or sa.get("automountServiceAccountToken") is not False
                or "iam.gke.io/gcp-service-account" in sa["metadata"].get("annotations", {})):
            raise ValueError(f"{name}: expected a dedicated infra account without GSA impersonation")
        if stores[STORE + "-" + ns] != {
            "conditions": [{"namespaces": [ns]}],
            "provider": {"gcpsm": {
                "projectID": PROJECT,
                "auth": {"workloadIdentity": {
                    "clusterLocation": "us-central1-c", "clusterName": "prow",
                    "serviceAccountRef": {"name": name, "namespace": "infra"},
                }},
            }},
        }:
            raise ValueError(f"{ns}: store must select just its namespace and reader")
    return sorted(grants)


def main(path):
    rendered = subprocess.check_output(
        ["kustomize", "build", "infrastructure/gcp/external-secrets/post"], cwd=ROOT)
    docs = subprocess.check_output(
        ["yq", "eval", "--no-doc", "-j", "-I=0", ".", "-"], input=rendered)
    with open(path, encoding="utf8") as records:
        grants = readers(map(json.loads, records), map(json.loads, docs.splitlines()))
    for ns, key in grants:
        print(key, f"{POOL}/subject/ns/infra/sa/eso-{ns}", sep="\t")


if __name__ == "__main__":
    main(sys.argv[1])
