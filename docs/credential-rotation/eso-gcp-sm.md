# `ee-gcp-sm` credential rotation (External Secrets → GCP Secret Manager)

This procedure covers the static Google service account keys used by External
Secrets Operator (ESO) on tencentcloud and prod2 in project `pingcap-testing-account`.
For GKE, see [Workload Identity setup and rollback](../gke-eso-workload-identity.md).

## What it is

The following clusters use a static key for the `ee-gcp-sm` ClusterSecretStore.

| Cluster | Manifest | Key Secret |
|---|---|---|
| tencentcloud | `infrastructure/tencentcloud/external-secrets/post/css-ee-gcp-sm.yaml` | `flux-system/gcp-sm-sa-secret` |
| prod2 | `infrastructure/prod2/external-secrets/post/css-ee-gcp-sm.yaml` | `flux-system/gcp-sm-sa-secret` |

In every case the store authenticates with `provider.gcpsm.auth.secretRef` →
key `secret-access-credentials` of that Secret, i.e. a **static service account
JSON key**. The Secret is prepared manually; nothing in Git or Secret Manager
manages it. ESO itself runs in the `infra` namespace
(`infrastructure/<cluster>/external-secrets/release/release.yaml`).

## Blast radius

The Google service account determines what the shared store can read.
In any allowed namespace, a principal with permission to create or modify
an `ExternalSecret` can request **any secret of the GCP project** through
this store. This includes GKE after switching to Workload Identity.

- Adding a namespace to that list is a security decision, not a plumbing change.
  It needs the owner of the namespace and the security reviewer to agree.
- `prow-test-pods` is the namespace that runs untrusted PR code and it is in the
  gcp and tencentcloud lists today. Isolating it onto a narrower, secret-scoped
  store is tracked separately and is the highest-value fix in this area; do not
  "simplify" it back into `ee-gcp-sm`.
- `apps/gcp/chatops-lark` reads only its own `gcp_chatops_lark_json` blob from
  this store. The ExternalSecret that materialised the org-wide
  `github-bot-token` there is gone because nothing consumed it; do not add a
  GitHub PAT back into that namespace.

## Rotation

Rotate static keys every 90 days on tencentcloud and prod2.
The key has no expiry of its own, so the trigger is a calendar, and the named
owner in the security tracking issue is responsible for it.

### 1. Create the new key

```bash
gcloud iam service-accounts keys create ./eso-gcp-sm-$(date +%Y%m%d).json \
  --iam-account="${SA_EMAIL}" \
  --project=pingcap-testing-account
```

The service account is the one the existing key was issued for (see the current
Secret) and it has project-level `roles/secretmanager.secretAccessor` on
`pingcap-testing-account`. Do not widen it: if a narrower, per-secret grant is
workable, prefer that (see
`docs/github-actions-secrets/rollout-and-operations.md` for the secret-level
grant pattern).

### 2. Replace the Secret

On tencentcloud and prod2 the Secret lives in `flux-system`.

```bash
kubectl -n flux-system create secret generic gcp-sm-sa-secret \
  --from-file=secret-access-credentials=./eso-gcp-sm-$(date +%Y%m%d).json \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n infra rollout restart deploy/external-secrets
```

The Secret key name must stay `secret-access-credentials`; the store references
that key literally.

### 3. Verify

```bash
# Every cluster you touched.
kubectl get clustersecretstore ee-gcp-sm \
  -o jsonpath='{.status.conditions[?(@.type=="Ready")]}'

# A sample consumer on the same cluster.
kubectl -n <namespace> get externalsecret <name> \
  -o jsonpath='{.status.conditions[?(@.type=="Ready")]}'
```

A `Ready=False` store means every `ExternalSecret` on that cluster is stale;
roll back by writing the previous key back (see below) before continuing.

### 4. Retire the old key

Check the key ID against all remaining clients and any GKE rollback copy.
Only retire it once all users of that key have migrated.

```bash
gcloud iam service-accounts keys list --iam-account="${SA_EMAIL}" \
  --project=pingcap-testing-account
gcloud iam service-accounts keys delete <old-key-id> \
  --iam-account="${SA_EMAIL}" --project=pingcap-testing-account
rm ./eso-gcp-sm-$(date +%Y%m%d).json
```

Never leave the JSON key in a checkout; `gitleaks` runs on every PR.

### Rollback

Key Secrets are not versioned. Keep the previous JSON outside the repository
(secret manager of the operator's choice) or re-issue a key and update the
Secret again. Either way the recovery path is: write a working key into
`gcp-sm-sa-secret`, restart the ESO controller in `infra`, confirm the store is
`Ready`.
