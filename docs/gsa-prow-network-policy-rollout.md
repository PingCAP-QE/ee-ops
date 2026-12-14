# Network-policy activation review for GSA on GCP prow

The selected long-term target is the existing `prow` cluster in
`pingcap-testing-account`, zone `us-central1-c`. This plan does not introduce
a separate cluster. It is a review document, not an automatically applied
cluster update.

## Observed baseline, 2026-12-14

Read-only gcloud and kubectl queries found:

- GKE control plane `1.37.1-gke.1552000`, NetworkPolicy add-on disabled and
  `networkPolicy` empty. No Calico/anetd DaemonSet was present.
- Nine node pools and fourteen nodes. Pool counts at observation:
  `pool-apps-t2d=2`, `whitelist-nat=1`, `nap-e2-standard-32-1bxoloa6=1`,
  `nap-t2d-standard-8-1mel5vm8=1`, `nap-e2-standard-16-13f3te3m=1`,
  `nap-c4d-standar-32-17ar0cvg=1`, `nap-c4d-standard-4-3qxe51yp=2`,
  `nap-c4d-standard-8-98ovf2zi=4`, `nap-c4d-standard-2-qptthpi4=1`.
  Autoscaling means this inventory must be refreshed before the change.
- Twenty-two NetworkPolicies across nine namespaces. Egress policies already
  exist in `dl-approval`, `flux-system`, `github-token-broker` and `prow`.
  Other selected workloads include authentication, Kafka, Tekton and tibuild.
  Enabling enforcement affects those existing policies as well as GSA.
- The configured maintenance recurrence is `FREQ=WEEKLY;BYDAY=SA,SU`, with
  a 24-hour window beginning at `02:00 UTC` per occurrence. Confirm the current
  policy and exclusions with the operator before scheduling.
- PDBs observed for dashboard, authzd, token broker, Kyverno and Kafka;
  these are not a complete availability guarantee for all CI workloads.

## Work before the cluster update

1. Refresh pool sizes, upgrade strategies, surge capacity, autoscaler settings,
   scheduled CI jobs, PDBs and any manually deployed Pods. Establish an agreed
   maintenance window, drain/queue behavior, capacity/quota headroom and
   recovery owner. The change can recreate nodes across all node pools.
2. Export and review all current NetworkPolicies and actual traffic. Check
   DNS, GitHub API, registry, metadata/Workload Identity, Kubernetes API,
   webhook, gateway, Kafka and controller callbacks for selected workloads.
   Existing declarative-only policies may omit dependencies. Repair and
   validate those rules in a separate reviewed change before enforcement.
3. Restrict candidate log readers, storage IAM, Kubernetes readers and inherited
   Secret Manager readers first. The shared `ee-gcp-sm` store is backed by a
   key credential, and project IAM currently includes unconditional Secret
   Accessor grants to `external-secrets-sa` and `gcp-sm-github-actions`.
   Confirm the key's actual identity without dumping the key, inventory all
   consumers, and review a scoped IAM migration excluding the four GSA keys.
   A namespaced SecretStore and per-secret grants alone do not remove inherited
   access. Test denial through ordinary shared-store/CI credentials as well as
   successful reads through the dedicated sync identity;
   keep the inactive GSA overlay unreferenced and its zero-Pod quota in place.
   Stage only synthetic probes after the underlying network change is ready.
4. Obtain approval for the concrete shared-cluster maintenance change after
   the traffic review and availability plan are complete. A choice to reuse
   `prow` alone does not establish a maintenance window or accept disruption.

## Proposed operator commands, after review

Google documents that both the add-on and node enforcement are required,
and that enabling enforcement recreates nodes, respecting maintenance
policies. Do not run these commands as part of applying the GSA overlay:

```bash
gcloud container clusters update prow \
  --project=pingcap-testing-account --zone=us-central1-c \
  --update-addons=NetworkPolicy=ENABLED

gcloud container clusters update prow \
  --project=pingcap-testing-account --zone=us-central1-c \
  --enable-network-policy
```

Verify actual add-on/enforcement state and node completion with gcloud,
Calico readiness and controlled allow/deny probes. A successful update API
response or a stored NetworkPolicy object does not prove the boundary works.
Do not force a same-version node upgrade outside the agreed window.

## Acceptance and recovery

- Existing Prow/Tekton, auth, gateway, delivery and registry paths still work;
  measure job completion, webhook delivery and controller readiness.
- Every eligible node enforces policies. In a dedicated synthetic test scope,
  verify a selected destination works while cross-namespace traffic,
  arbitrary internet, metadata and Kubernetes API access fail as designed.
  Probe actual planned workload identities and node placements, not only an
  administrator/debug Pod. Leave candidate jobs held until their dependency,
  storage, logs, TiUP and cross-run negative checks also pass.
- Stop rollout on unexpected failures. Restore missing narrowly scoped allow
  rules from the traffic review, rather than adding a broad GSA egress rule.
  Disabling node enforcement also recreates nodes and is not an instant
  rollback; disabling only the add-on is not a safe recovery procedure.
  Keep GSA candidate execution stopped throughout recovery.
- Record timestamps, refreshed inventory, policy revisions, probe results,
  CI impact and the operator's go/no-go decision without private source or
  advisory metadata.

References: [GKE network policy enforcement and node recreation](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/network-policy),
[Workload Identity metadata egress requirements](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/network-policy#network_policy_and_workload_identity_federation_for_gke),
[inactive GSA manifests](../apps/gcp/security-ci/README.md).
