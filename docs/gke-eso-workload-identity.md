# GKE shared Secret Manager store

The `ee-gcp-sm` ClusterSecretStore keeps its existing namespace allowlist
and Google service account. Only the authentication method changes. All
consumers still share the Google account's project-level read access.
TKE, prod2 and the separate GitHub Actions store are outside this change.

## Prepare the identity

1. Reconcile the `external-secrets-post` Kustomization in `infra` on the
   GKE `prow` cluster. The dedicated `infra/eso-gcp-sm` account does not
   replace the ESO controller's own Kubernetes service account.
2. Verify the current Google account and workload pool before granting
   access. Restrict Pod creation and ServiceAccount token requests in
   `infra` to trusted operators. The ESO controller must be able to request
   tokens for this account.
3. An IAM administrator grants the Kubernetes account permission to
   impersonate the existing Google account. Use a service-account binding
   only. No additional Secret Manager grant is required.

```bash
project=pingcap-testing-account
account="external-secrets-sa@${project}.iam.gserviceaccount.com"
member="serviceAccount:${project}.svc.id.goog[infra/eso-gcp-sm]"
gcloud iam service-accounts add-iam-policy-binding "$account" \
  --project="$project" --member="$member" --role=roles/iam.workloadIdentityUser
```

## Verify and switch

Before changing the shared store, use the proposed provider settings in
a temporary store restricted to `infra`. Require a successful test sync of
an existing approved key with a constant output template and a disposable
target. Inspect only the sync condition and timestamp. Remove the temporary
resources. A Ready store alone does not prove a secret can be read.

Switch the existing store in place. Confirm it is Ready and every consumer
has a successful refresh newer than the change. Verify gateway certificates,
Prow, Jenkins and Flux. If authentication fails, revert the store change
while the original bootstrap Secret is available. Verify recovery before
removing any new IAM binding.

After the rollback window, confirm no GKE consumer needs the old
`infra/gcp-sm-sa-secret` before retiring that copy. Check key IDs and
other clients before disabling any cloud key. TKE and prod2 still use
static credentials. Keep the Google account and its existing read role.
