# Broker policy key bootstrap

The public repository holds two age recipients. Only the dedicated broker
policy sync needs decryption. Keep the GitHub App key and the existing policy
ExternalSecrets in place. Neither uses these keys.

Before merging the bootstrap, an authorized operator must provision the two
matching identity files in the Secret Manager project used by ee-gcp-sm.
Check each public recipient with `age-keygen -y FILE` against .sops.yaml
(GCP first, Tencent Cloud second). Store the complete identity file, including
its line endings. Never put identities or decrypted grants in a PR or CI log.

| Cluster | Secret Manager entry |
| --- | --- |
| gcp | github-token-broker-policy-sops-gcp |
| tencentcloud | github-token-broker-policy-sops-tencentcloud |

Use the existing secret provisioning process. Do not change project IAM or
the ClusterSecretStore namespace allowlist. Both stores use the same project.
Distinct names select different keys but do not enforce cloud IAM isolation.

After reconciliation, in each context check the ExternalSecret before enabling
the policy sync.

```sh
kubectl --context "$context" -n github-token-broker wait \
  --for=condition=Ready externalsecret/github-token-broker-policy-sops --timeout=3m
```

For rotation, stage the replacement alongside the current identity in the
cluster's age key file. Wait for ESO to sync. Replace the recipient in
.sops.yaml, run `sops updatekeys` on the encrypted manifest, then rotate its
data key with `sops rotate -i`. Verify independent decryption in both
clusters before retiring the old identity. Retain recovery material for
rollback commits per the team's key retention policy.

## Verify the parallel policy

The two dedicated Flux Kustomizations use the same single-manifest directory.
Flux generates its resource list automatically. Keep this directory separate
from the apps overlays so only the decrypting controllers apply the Secret.
The existing ExternalSecrets remain authoritative for the brokers.

Before merge, compare the candidate with both live policies from a trusted
checkout. Repeat with each identity. Run the envelope check **before pushing**
because CI cannot undo publication of plaintext.

```sh
python3 scripts/check_broker_policy.py
SOPS_AGE_KEY_FILE="$identity" python3 scripts/verify_broker_policy.py \
  --gcp "$gcp_context" --tencentcloud "$tke_context" --local
```

After reconciliation, wait for the github-token-broker-policy Kustomization
in the github-token-broker namespace on each cluster. Run the same verification
without --local to compare both live and both parallel Secrets byte for byte.
Stop if any check fails. If the live policy changed, re-import the current
version from a trusted context and have a second operator verify it.

To import, pipe the original base64 value directly to SOPS. Write only the
encrypted result to disk. Run from the repository root with shell tracing off.

```bash
set -euo pipefail
file=apps/_base/github-token-broker-policy/policy.sops.yaml
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
kubectl --context "$gcp_context" -n github-token-broker get secret github-token-broker-policy -o json |
  jq -e 'select(.data["policy.yaml"] | length > 0) |
    {apiVersion:"v1", kind:"Secret", type:"Opaque",
     metadata:{name:"github-token-broker-policy-gitops", namespace:"github-token-broker"},
     data:{"policy.yaml":.data["policy.yaml"]}}' |
  sops encrypt --filename-override "$file" --input-type json --output-type yaml > "$tmp"
mv "$tmp" "$file"
python3 scripts/check_broker_policy.py
```

Review recipient changes separately. For policy changes, compare decrypted
grants in a trusted environment. The public envelope check cannot validate
authorization semantics. Do not switch the HelmRelease until separately
reviewed. While both releases still reference the original Secret, reverting
the parallel sync prunes only the unused copy.
