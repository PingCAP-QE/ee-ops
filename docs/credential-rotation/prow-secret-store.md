# Prow job secrets

`prow-test-pods` uses `ClusterSecretStore/ee-prow-sm` on GKE and TKE. The
`prow` control plane stays on its existing store. Each job namespace can
request any key granted to its own reader. Keep the Pod credential policies
and ExternalSecret RBAC in place.

## Before merging

Use the [generated Prow inventory](../external-secrets-scope.md#dedicated-prow-store-outside-the-shared-totals)
as the grant list. Review the rendered keys for each cluster separately.
Grant `roles/secretmanager.secretAccessor` on each listed **secret** in
`pingcap-testing-account`. Do not grant a project role or reuse the shared
Google service account.

- GKE uses the direct [Workload Identity principal](https://external-secrets.io/v0.19.0/provider/google-secrets-manager/)
  for `infra/eso-prow-sm`. No Google service account annotation is needed.
  Use the project number in the principal URI and the project ID in the pool name.
- TKE uses a separate Google service account, `eso-prow-tke@pingcap-testing-account.iam.gserviceaccount.com`.
  Prepare its JSON key as `flux-system/prow-gcp-sm-sa-secret` under
  `secret-access-credentials` on TKE only. Keep the key outside Git and out of
  the job namespace. Never copy the shared key.

For each reviewed key, use the matching member below.

```bash
project=pingcap-testing-account
number=$(gcloud projects describe "$project" --format='value(projectNumber)')
gke="principal://iam.googleapis.com/projects/$number/locations/global/workloadIdentityPools/$project.svc.id.goog/subject/ns/infra/sa/eso-prow-sm"
tke="serviceAccount:eso-prow-tke@$project.iam.gserviceaccount.com"
gcloud secrets add-iam-policy-binding "${key:?select a reviewed secret}" \
  --project="$project" --role=roles/secretmanager.secretAccessor \
  --member="${member:?set to the matching gke or tke principal}"
```

Stage only `css-ee-prow-sm.yaml` from each cluster's external-secrets overlay
on that cluster. Check the new store is Ready. Before switching consumers,
verify the listed keys using temporary ExternalSecrets with disposable
targets and a constant output template. Require a successful refresh for each
key and a permission denial for an approved out-of-scope test key. Remove the
probes. Do not proceed if either identity can read project-wide secrets.

## Rollout and rotation

After Flux applies the changes, confirm 9 GKE and 7 TKE job ExternalSecrets
report `SecretSynced` with refresh times newer than the cutover. Check that
the shared store rejects the job namespace and the job store rejects other
namespaces. Keep existing Secret names and preserve targets during rollback.
The stores and consumers reconcile independently, so a transient sync error
is possible until both are applied.

On TKE rotate the dedicated key every 90 days. Create a replacement on
the same dedicated account, update only `flux-system/prow-gcp-sm-sa-secret`,
then verify all seven consumers refreshed before retiring the previous key.
If rotation fails, restore the previous dedicated key. For a failed cutover,
repair the grants or credential first. Reverting the migration would restore
project-wide access to the job namespace.
