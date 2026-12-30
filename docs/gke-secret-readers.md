# GKE Secret Manager readers

Each namespace uses one ClusterSecretStore named `ee-gcp-sm-<namespace>`.
Its sole allowed namespace and its dedicated `infra/eso-<namespace>`
ServiceAccount must match. The six Jenkins agent namespaces have distinct
readers even though they currently consume the same registry credential.

[External Secrets](https://external-secrets.io/v0.19.0/provider/google-secrets-manager/)
requests a short-lived token in infra. The unannotated ServiceAccount uses
[direct GKE Workload Identity access](https://cloud.google.com/kubernetes-engine/docs/how-to/workload-identity).
No application needs to run as a reader. Restrict Pod creation and token
requests in infra to trusted operators. The project currently has one GKE
cluster. Re-evaluate name-based principals before sharing its workload pool
with another cluster.

## Stage the readers

1. Verify the GKE project number is 890604261603, the workload pool is
   `pingcap-testing-account.svc.id.goog` and the cluster is `prow` in
   `us-central1-c`. Check for existing grants and accounts using the proposed
   names before introducing them.
2. Reconcile the new accounts and stores while keeping the original
   `ee-gcp-sm` available to its consumers. No application switches at this step.
3. Generate the required secret and principal pairs from a reviewed revision.
   Compare with the [scope inventory](external-secrets-scope.md) and the live
   ExternalSecrets. Check every change, especially grants for PR workloads.
   Stop if either inventory is incomplete or differs from production.

```bash
work=$(mktemp -d)
ESO_SCOPE_INVENTORY_DEBUG_DIR="$work" bash scripts/eso-scope-inventory.sh --check &&
  python3 scripts/check_gke_secret_readers.py "$work/external-secrets.jsonl" > "$work/readers.tsv"
cat "$work/readers.tsv"
```

The routine Terraform runner cannot write Secret Manager IAM. An authorized
IAM administrator can add the approved bindings below. Never execute grants
from an unreviewed branch. CI only generates the list and has no cloud access.

```bash
while IFS=$'\t' read -r secret principal; do
  gcloud secrets add-iam-policy-binding "$secret" \
    --project=pingcap-testing-account --role=roles/secretmanager.secretAccessor \
    --member="$principal" --condition=None --quiet >/dev/null || break
done < "$work/readers.tsv"
```

## Gate the switch

- Check every binding at secret level, including any extra bindings left from
  earlier inventories. No reader should inherit project-wide access. Remove
  obsolete grants only after confirming the corresponding consumer has gone.
- Require each new store to be Ready. Using temporary ExternalSecrets with a
  constant output template and disposable targets, verify a permitted sync,
  rejection of a foreign store, and rejection of a key outside the reader's
  grants. Inspect only conditions. Delete the temporary objects and targets.
  Readiness alone cannot prove permission to access a specific secret.
- Switch the consumers only after these checks. Compare namespace, resource
  name, target, key and property with the pre-switch inventory. Require each
  ExternalSecret to report a fresh successful sync after the change. Verify
  critical consumers including Flux, Prow, Jenkins, GitHub token broker and
  gateway certificates.
- For recovery, take the original `css-ee-gcp-sm.yaml` and its Kustomization
  entry from the revision before cutover. Restore them through Flux and wait
  for the old store to be Ready. Revert the consumer changes, verify fresh
  successful syncs, then remove only grants added for now-unused readers.
  For each such binding use `gcloud secrets remove-iam-policy-binding` with the
  exact same project, secret, role, member and condition as the added grant.
  Keep the bootstrap Secret until rollback is no longer needed. Then retire
  the GKE copy through an explicit credential review. Check the key IDs and
  remaining consumers before disabling any cloud key or project role. TKE
  and prod2 still use static credentials. The separate GitHub Actions
  SecretStore is outside this migration.
