"""Check the public tree without giving pull request jobs any decryption key."""
import json
from pathlib import Path
import subprocess
import sys


def read_yaml(path):
    # yq v4.6 (CD Test) and recent v4 releases both accept -j.
    return json.loads(subprocess.check_output(
        ["yq", "eval", "-j", ".", str(path)], stderr=subprocess.DEVNULL
    ))


def check():
    directory = Path("apps/_base/github-token-broker-policy")
    if not directory.exists():  # Bootstrap precedes the encrypted policy.
        return True
    policy = directory / "policy.sops.yaml"
    if list(directory.iterdir()) != [policy] or policy.is_symlink():
        return False
    doc = read_yaml(policy)
    recipients = read_yaml(".sops.yaml")["creation_rules"][0]["age"].split(",")
    expected = {key.strip() for key in recipients}
    metadata = doc["sops"]
    return (
        set(doc) == {"apiVersion", "kind", "metadata", "type", "data", "sops"}
        and doc["apiVersion"] == "v1" and doc["kind"] == "Secret"
        and doc["type"] == "Opaque"
        and doc["metadata"] == {
            "name": "github-token-broker-policy-gitops",
            "namespace": "github-token-broker",
        }
        and set(doc["data"]) == {"policy.yaml"}
        and doc["data"]["policy.yaml"].startswith("ENC[AES256_GCM,")
        and len(expected) == len(metadata["age"]) == 2
        and {entry["recipient"] for entry in metadata["age"]} == expected
        and metadata["mac"].startswith("ENC[AES256_GCM,")
        and not any(metadata.get(k) for k in (
            "kms", "gcp_kms", "azure_kv", "hc_vault", "pgp", "key_groups"
        ))
    )


if __name__ == "__main__":
    try:
        if check():
            sys.exit(0)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError,
            subprocess.CalledProcessError):
        pass
    sys.exit("Expected one encrypted broker Secret with both approved age recipients")
