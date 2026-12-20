# Public billing: Shanghai T-3

Eleven independent CronJobs use `sync-public-billing-daily`. Alibaba keeps its
existing `sync-alibaba-public-daily` CronJob. Only AWS `296171618728` uses the
[updated daily allowlist](https://github.com/PingCAP-QE/ee-apps/actions/runs/50458693177)
via an image override in `kustomization.yaml`. Other importers retain their pins.

| Asia/Shanghai | Accounts after cutover |
| --- | --- |
| 20:00 | Five explicit GCP projects in `accounts.yaml` |
| 20:30 | AWS `676546228356`, `131464424160`, `296171618728`, `986330900858` |
| 21:00 | AWS `380838443567` **only** with `tag_used_by=prod-us-west-2-f04` |
| 21:30 | Azure Dev `aaa5414d-7537-4e24-99bd-a7a841221810` |
| 22:00 | Alibaba `5028760335873601` (existing `../cronjobs.yaml`) |

The starts follow observed upstream updates, not a guaranteed completion SLA.
The 09:10 Shanghai freshness check expects the previous night's target (today
minus four days) for these twelve accounts after cutover. For example, the December 16
nightly run imports through December 13; check for December 13 on December 17.

Each Job owns one account. It fills missing usage dates in order through the
Shanghai calendar date minus three days. This is not a finality guarantee.
Already published days are not reread or corrected automatically, including
any Alibaba day published ahead of the new cutoff. Historical corrections
require separate approval. Empty source data is not a successful zero day.

## Replaced imports

These four CronJobs are removed from GitOps, not retained as fallback writers.
Names below omit the `cost-insight-sync-` prefix.

| Retired CronJob | Replacement |
| --- | --- |
| `gcp-billing-summary` | Five independent GCP jobs |
| `aws-warehouse-summary` | Four ordinary AWS jobs after cutover |
| `aws-f04-billing-summary` | One F04-only job |
| `azure-warehouse-summary` | One Azure Dev job; no Azure Prod job |

On 2026-12-20, all four suspended live remnants were deleted from GKE Prow,
namespace `apps`, after exclusion from Flux inventory and rendered manifests
was verified and credential-free templates were archived privately. Each API
`DeleteOptions` used `propagationPolicy: Orphan` with exact UID **and**
resourceVersion preconditions; all four subsequent lookups returned `NotFound`.
All 33 historical child Jobs were retained. The recovery inspector, AWS Split
Cost `946646677266`, and the twelve replacement routes were unchanged.

The old hourly recovery inspector depends on the removed AWS template and
must remain suspended. Do not point it at any new job. Each account has its
own Kubernetes retry budget and daily binding.

## Release gate

1. Verify the official cost-insight release digest and both CLI entrypoints.
   Confirm all twelve daily registrations and the historical handoff, with
   no incompatible pending binding or concurrent writer. Keep the legacy
   billing importers and recovery inspector held. Do not release their holds,
   start the raw commands or change the shared native, AWS Split Cost,
   Tencent, or utilization schedules.
2. Verify the rendered image for each account. Remove the 8728 override when
   the shared template moves to a release that includes its daily admission.
   Update the Dashboard HelmRelease tag for the matching T-4 check via the
   existing Kustomize replacements; keep its 09:10 schedule. Render
   `kubectl kustomize apps/gcp` from the repository root and verify the account
   list, flags, `Forbid`, `backoffLimit: 4`, direct warehouse identity and
   AWS/Azure TCMS configuration. Never apply the unrendered account fragments.
3. Before rollout, confirm the four old imports are suspended and have no active
   Jobs or Pods. Preserve required historical logs before pruning. Never remove
   the reconciliation holds while Flux still desires the old templates.
4. After reconciliation, verify that all four names have left the Flux `apps`
   inventory **and** the cluster. `reconcile: disabled` can leave live objects
   behind despite `prune: true`. For any survivor, require separate production
   approval, verify the exact UID, suspension and absence of active children
   again, then remove only that CronJob with orphan propagation to retain Jobs.
   Do not delete billing data, checkpoints, shared RBAC or other held schedules.
5. After approved rollout, verify the Flux revision, live CronJob specs and
   running Pod image IDs. For the first new day, reconcile source count and USD
   list cost against summary, attribution and the active native publication,
   including detail/fallback conservation and an empty attribution queue.
   A caught-up Job should issue no BigQuery reads.

On failure, suspend only the affected account using the approved GitOps
procedure. Check the binding, queue, publication pointer and any surviving
TiDB transaction before manual intervention. Do not clear state, force a
new owner, or run a parallel repair. Resume only with the original input and
lookup binding. The next eligible run can catch up from the first missing day.
