"""Compare both live policies and either a local candidate or both shadow Secrets."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ACTIVE = "github-token-broker-policy"
SHADOW = ACTIVE + "-gitops"
FILE = Path("apps/_base/github-token-broker-policy/policy.sops.yaml")


def live(context, name):
    return subprocess.check_output([
        "kubectl", "--context", context, "--namespace", "github-token-broker",
        "get", "secret", name, "-o", r"jsonpath={.data.policy\.yaml}",
    ])


def verify():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcp", required=True, help="GCP kubectl context")
    parser.add_argument("--tencentcloud", required=True, help="Tencent Cloud kubectl context")
    parser.add_argument("--local", action="store_true", help="decrypt the candidate with sops")
    args = parser.parse_args()
    if args.gcp == args.tencentcloud:
        parser.error("provide distinct contexts")
    copies = [live(c, ACTIVE) for c in (args.gcp, args.tencentcloud)]
    if args.local:
        plaintext = subprocess.check_output(
            ["sops", "decrypt", "--output-type", "json", str(FILE)]
        )
        copies.append(json.loads(plaintext)["data"]["policy.yaml"])
    else:
        copies.extend(live(c, SHADOW) for c in (args.gcp, args.tencentcloud))
    policies = [base64.b64decode(value, validate=True) for value in copies]
    if not policies[0] or any(value != policies[0] for value in policies):
        sys.exit("Missing or different broker policy. Stop the migration.")
    print(f"{len(policies)} identical policies, SHA256 {hashlib.sha256(policies[0]).hexdigest()}")


if __name__ == "__main__":
    verify()
