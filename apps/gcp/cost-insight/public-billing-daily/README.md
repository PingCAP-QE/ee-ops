# Public billing: Shanghai T-3

The ten CronJobs in this directory are **staged, not enabled**. The pinned
predecessor does not implement `sync-public-billing-daily`. Do not start a Job
from these templates or unsuspend them until the release gate below is met.
Alibaba keeps its existing CronJob and compatible `sync-alibaba-public-daily`
command; the image controls whether it uses T-2 or T-3.

| Asia/Shanghai | Accounts after cutover |
| --- | --- |
| 12:10 | Five explicit GCP projects in `accounts.yaml` |
| 12:50 | Alibaba `5028760335873601` (existing `../cronjobs.yaml`) |
| 15:10 | AWS `676546228356`, `131464424160`, `986330900858` |
| 16:10 | Azure Dev `aaa5414d-7537-4e24-99bd-a7a841221810` |
| 23:30 | AWS `380838443567` **only** with `tag_used_by=prod-us-west-2-f04` |

Each Job owns one account. It fills missing usage dates in order through the
Shanghai calendar date minus three days. This is not a finality guarantee.
Already published days are not reread or corrected automatically, including
any Alibaba day published ahead of the new cutoff. Historical corrections
require separate approval. Empty source data is not a successful zero day.

## Release gate

1. Verify the official cost-insight release digest and both CLI entrypoints.
   Confirm all eleven public registrations and the historical handoff, with
   no incompatible pending binding or concurrent writer. Keep the legacy
   billing importers and recovery inspector held. Do not release their holds,
   start the raw commands or change the shared native, AWS Split Cost,
   Tencent, or utilization schedules.
2. Pin the same verified T-3 image in `daily-template.yaml` and the existing
   Alibaba CronJob, then enable the new template in the same reviewed change.
   Update the Alibaba runbook and schedule comment with that release. Render
   `kubectl kustomize apps/gcp` from the repository root and verify the account
   list, flags, `Forbid`, `backoffLimit: 4`, direct warehouse identity and
   AWS/Azure TCMS configuration. Never apply the unrendered account fragments.
3. After approved rollout, verify the Flux revision, live CronJob specs and
   running Pod image IDs. For the first new day, reconcile source count and USD
   list cost against summary, attribution and the active native publication,
   including detail/fallback conservation and an empty attribution queue.
   A caught-up Job should issue no BigQuery reads.

On failure, suspend only the affected account using the approved GitOps
procedure. Check the binding, queue, publication pointer and any surviving
TiDB transaction before manual intervention. Do not clear state, force a
new owner, or run a parallel repair. Resume only with the original input and
lookup binding. The next eligible run can catch up from the first missing day.
