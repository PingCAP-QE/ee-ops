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
