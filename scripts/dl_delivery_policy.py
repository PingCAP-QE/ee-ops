#!/usr/bin/env python3
"""Prepare or apply the reviewed GSA scope for the existing approval issuer.

Run with: uv run --no-project --with pyyaml python scripts/dl_delivery_policy.py
Default: read-only. --apply adds one Secret Manager version after runtime checks.
Never prints policy contents, issuer credentials or download capability URLs.
"""
import argparse
import copy
import json
import re
import subprocess

import yaml

PROJECT = "pingcap-testing-account"
SECRET = "gcp_dl_delivery_policy_json"
CONTEXT = "gke_pingcap-testing-account_us-central1-c_prow"
PREFIX = f"us-docker.pkg.dev/{PROJECT}/security/"
GSA = f"dl-delivery-reader@{PROJECT}.iam.gserviceaccount.com"
IMAGE = "ghcr.io/pingcap-qe/ee-apps/dl:v2026.12.13-19-g35a51fe0"


def extend_approval_scope(policy):
    result = copy.deepcopy(policy)
    issuers = result.get("issuers", [])
    matches = [i for i in issuers if i.get("id") == "delivery-approval"]
    if len(matches) != 1:
        raise ValueError("expected exactly one delivery-approval issuer")
    issuer = matches[0]
    repos = issuer.get("repositories")
    if not isinstance(repos, list) or not all(isinstance(r, str) for r in repos):
        raise ValueError("invalid approval repository list")
    pattern = issuer.get("allowed_tags", "")
    if not all(re.fullmatch(pattern, f"pull-1-0123456_linux_{arch}") for arch in ("amd64", "arm64")):
        raise ValueError("existing tag policy does not allow GSA tags; review it separately")
    if PREFIX not in repos:
        repos.append(PREFIX)
    return result


def read_json(args, data=None):
    process = subprocess.run(args, input=data, capture_output=True, check=True)
    return json.loads(process.stdout)


def verify_runtime():
    for name in ("dl-management", "dl-public"):
        account = read_json(["kubectl", "--context=" + CONTEXT, "-n", "dl", "get", "serviceaccount", name, "-o", "json"])
        if account["metadata"].get("annotations", {}).get("iam.gke.io/gcp-service-account") != GSA:
            raise ValueError("delivery workload identity migration is not ready")
        deploy = read_json(["kubectl", "--context=" + CONTEXT, "-n", "dl", "get", "deployment", name, "-o", "json"])
        status = deploy.get("status", {})
        replicas = deploy["spec"].get("replicas", 1)
        if (replicas < 1 or status.get("observedGeneration", 0) < deploy["metadata"]["generation"]
                or status.get("replicas", 0) != replicas
                or status.get("updatedReplicas", 0) != replicas
                or status.get("readyReplicas", 0) != replicas
                or status.get("availableReplicas", 0) != replicas
                or status.get("unavailableReplicas", 0) != 0
                or status.get("terminatingReplicas", 0) != 0):
            raise ValueError("delivery rollout is not ready")
        workload = deploy["spec"]["template"]["spec"]
        if workload.get("serviceAccountName") != name:
            raise ValueError("delivery workload does not use the reviewed Kubernetes identity")
        if any(c["image"] != IMAGE for c in workload["containers"]):
            raise ValueError("delivery image differs from the reviewed release")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="add one reviewed policy Secret version")
    args = parser.parse_args()
    metadata_args = ["gcloud", "secrets", "versions", "describe", "latest", "--secret=" + SECRET,
                     "--project=" + PROJECT, "--format=json"]
    version = read_json(metadata_args)["name"]
    original = read_json(["gcloud", "secrets", "versions", "access", version.rsplit("/", 1)[1],
                          "--secret=" + SECRET, "--project=" + PROJECT])
    try:
        policy = yaml.safe_load(original["policy.yaml"])
    except (KeyError, yaml.YAMLError):
        raise ValueError("existing policy YAML is missing or invalid") from None
    updated = extend_approval_scope(policy)
    changed = updated != policy
    result = {"mode": "apply" if args.apply else "read_only", "issuer": "delivery-approval",
              "repository": PREFIX, "changed": changed,
              "previous_version": version.rsplit("/", 1)[1]}
    if args.apply and changed:
        verify_runtime()
        if read_json(metadata_args)["name"] != version:
            raise ValueError("policy changed concurrently; reread before applying")
        document = dict(original)
        document["policy.yaml"] = yaml.safe_dump(updated, sort_keys=False)
        added = read_json(["gcloud", "secrets", "versions", "add", SECRET, "--data-file=-",
                           "--project=" + PROJECT, "--format=json"], json.dumps(document).encode())
        result["new_version"] = added["name"].rsplit("/", 1)[1]
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, AttributeError, re.error, subprocess.CalledProcessError):
        # Upstream output or YAML errors may contain secrets. Do not echo them.
        raise SystemExit("Policy update aborted; no policy or credential details were logged.") from None
