# AWS / Azure warehouse daily jobs

The ordinary AWS, F04 and Azure Dev warehouse imports below are retired in
favor of [per-account public billing](public-billing-daily/README.md). Do not
re-enable their old templates or the warehouse recovery inspector. AWS Split
Cost `946646677266` remains independent and unchanged.

## Historical scheduling policy — 2026-11-25

The following formal import schedules use `Asia/Shanghai` (Beijing time), not UTC:

| CronJob suffix | Daily time | Scope |
| --- | --- | --- |
| `sync-aws-billing-summary` | 12:40 | AWS split account `946646677266` only |
| `sync-aws-warehouse-summary` | 15:10 | Four ordinary AWS accounts listed below |
| `sync-azure-warehouse-summary` | 16:10 | Azure `aaa5414d-7537-4e24-99bd-a7a841221810` |
| `sync-aws-f04-billing-summary` | 23:30 | AWS F04 `380838443567` |

Keep these daily jobs enabled independently of historical rebuild success or
failure. Rebuild coordinators must yield to formal imports: reserve a quiet
window before each relevant daily start, including the maximum child runtime,
and do not start another batch while a conflicting formal job is active. Do not
use `suspend: true` or a Flux reconciliation hold on a formal CronJob to serialize
an ad hoc rebuild. This does not permit concurrent writes to the same source/day.

The retired `cost-insight-sync-azure-billing-summary` (12:30, legacy source) is
removed from GitOps, not retained as a suspended alternative. Azure's only daily
billing route is the 16:10 warehouse job. Keep existing cost facts and checkpoint
state; retiring the scheduler is not a data deletion or lock reset.

For old live migration holds, compare the desired and live command, explicit
accounts, Workload Identity and env before removing
`kustomize.toolkit.fluxcd.io/reconcile: disabled`; reconciliation can replace
manually patched template fields. The split AWS command must remain explicitly
scoped to `946646677266`, never expand to ordinary CUR accounts.

### Retired CronJob cleanup

- `cost-insight-sync-gcs-cache-last-seen` and
  `cost-insight-cleanup-gcs-cache-delete-cas`: retired Bazel cache maintenance
  ([#2504](https://github.com/PingCAP-QE/ee-ops/pull/2504)), not cost imports.
  The Bazel-cache freshness check was removed in
  [#2505](https://github.com/PingCAP-QE/ee-ops/pull/2505); the daily Dashboard
  freshness CronJob remains active. Before merging the manifest removal,
  export any needed historical logs: Flux pruning can garbage-collect the
  owned Jobs. After reconciliation, confirm both CronJobs are gone. Keep cache
  storage and indexes out of this cleanup.
- `cost-insight-sync-azure-billing-summary`: already removed from GitOps in
  [#2904](https://github.com/PingCAP-QE/ee-ops/pull/2904). The live object can
  remain because of its old `reconcile: disabled` annotation.
- `ci-rs-aws-lineage-supervisor`: a live-only, temporary supervisor for the
  June–August 2026 AWS lineage rebuild and its two one-off workers, not the
  daily `ci-rs-resource-serving-native-refresh`.

After merge and reconciliation, look up each live-only CronJob by exact name
in GKE Prow, namespace `apps`. If present, confirm it is suspended, absent
from Flux inventory, and has no active child Jobs or Pods; stop if any check
fails. Archive the live CronJob YAML, then delete only that CronJob using
`kubectl delete cronjob … --cascade=orphan` to retain historical Jobs and logs.
Leave `cost-insight-l4-azure-dev` (21:30 Beijing time), the
native refresh, cost tables, checkpoints, and shared service accounts intact.
See [public billing](public-billing-daily/README.md#replaced-imports) for retired-import cleanup.

The migration notes below are historical rollout evidence; their old-source
holds do not override this current daily-versus-rebuild scheduling policy.

## Application image, not mounted workers

Both CronJobs use `cost-insight sync-warehouse-billing-summary` from the application
image. Query adaptation, validation, scoped replacement, attribution and native
publication live in `ee-apps/cost-insight`, not an ops ConfigMap.

The following is the initial migration baseline; subsequent ordinary-AWS image updates are recorded below.

- Application: [ee-apps #804](https://github.com/PingCAP-QE/ee-apps/pull/804),
  merged on 2026-10-31 as `e71fd9245fd3084d198cbfb1b3ea91053da67847`.
- Official main release:
  [run 41154954036](https://github.com/PingCAP-QE/ee-apps/actions/runs/41154954036),
  tag `v2026.10.25-49-ge71fd92`.
- Multi-platform digest (amd64 + arm64):
  `sha256:fd11e3b746524bd048f2ce90e181ba85ba0be61a25bd8a1c85f8c8b76a89cd77`.
- The `cost-insight/` source tree is identical to preflighted branch commit
  `7e7ccd86d09b4e472fab2af57043b8f2c697dbe4`. This pin uses the merged main
  release, not the earlier branch image. The ops PR still requires its own merge
  authorization; source equivalence is not runtime validation of the new digest.

| CronJob suffix | Schedule (Asia/Shanghai) | Explicit source identities |
| --- | --- | --- |
| `sync-aws-warehouse-summary` | 15:10 daily | `131464424160`, `296171618728`, `676546228356`, `986330900858` |
| `sync-azure-warehouse-summary` | 16:10 daily | `aaa5414d-7537-4e24-99bd-a7a841221810` |

Source project/location are explicit env settings; credentials reuse
`apps/cost-insight-gcp-billing` Workload Identity. There are no new secrets or IAM
changes. Split account `946646677266`, F04, dormant Azure
`abd27163-b965-4217-8cba-2a4c799579fe`, registry identities and freshness thresholds
remain unchanged. The legacy AWS restriction and existing live legacy Azure
suspension are retained; never resume stale importers to restore coverage.

The application rereads five usage days ending at the latest actual source date
no later than UTC yesterday. It uses permanent raw sources, fixed per-query caps
(4 GiB for ordinary AWS after the Dec 4 release; 2 GiB for Azure), stable snapshots,
canonical aggregation and exact billing-partition/day replacement. Empty days and oversized backlogs fail closed. Each day verifies
summary → attribution → active native publication before continuing. Recent dates
remain provisional; revisions older than five days require a separate repair.
See the application README for the complete command contract and its tests.

## Ordinary AWS audit-read retry release — 2026-12-06

Only `cost-insight-sync-aws-warehouse-summary` advances to
[ee-apps #1042](https://github.com/PingCAP-QE/ee-apps/pull/1042), merged as
`08d7b54baa164f61c59a72eec48b3bc9a8f547e1`.

- Successful release: [run 47592020996](https://github.com/PingCAP-QE/ee-apps/actions/runs/47592020996).
- Verified tag: `v2026.12.6-1-g08d7b54b`.
- Verified digest: `sha256:dccbe5dfd36e64fde27e2bea276899f12f90f0cb51cf2f20f48ec93f55872000`.
- The image is `linux/amd64`; retain the existing architecture/compute-class selectors.
- Post-summary and post-native-publication SELECT audits use the existing bounded
  transport retry (at most three attempts), never replaying the preceding write.
  Timeouts and failed data checks still fail normally. Failure logs add only
  account/day, checkpoint phase and file/function/line caller metadata.

Keep the enabled 15:10 Asia/Shanghai schedule, four explicit accounts, ordinary
AWS 4 GiB/query budget, ownership/checkpoint guards and all other settings unchanged.
Azure, F04, split AWS and the standalone native refresher retain their own images.
This image upgrade is not authorization to clear checkpoints, replay a whole
worker or manually backfill. After an authorized merge and Flux reconciliation,
verify the live digest; the next formal run still needs publication/conservation
and freshness acceptance. The image alone is not proof of data recovery or a fix
for the underlying socket EOF.

## Ordinary AWS 4 GiB release — 2026-12-04

Only `cost-insight-sync-aws-warehouse-summary` advances to
[ee-apps #1040](https://github.com/PingCAP-QE/ee-apps/pull/1040), merged as
`70d6a02d3c5e3998c72e8fd3f97a9affc83d33f1`.

- Successful release: [run 47307223703](https://github.com/PingCAP-QE/ee-apps/actions/runs/47307223703).
- Verified tag: `v2026.11.29-51-g70d6a02d`.
- Verified digest: `sha256:92b6765f32e0b95778f175bdff97be21de78323c24504a68775d8bfe37eb0d4b`.
- This release is `linux/amd64`; the CronJob explicitly selects that architecture
  alongside the existing `ee-application` compute class.
- Ordinary AWS queries use **4 GiB per query**, retaining dry-run admission,
  actual-byte validation, account scope, source snapshots and the five-day window.
  Azure remains at 2 GiB; F04 remains at its existing 64 GiB. Neither CronJob,
  the split-account importer, nor the standalone native refresher changes here.

This is a GitOps image upgrade, not authorization to merge this ops PR, repair
checkpoints or backfill facts. After an authorized merge, confirm the live image
and run scoped publication/conservation/freshness acceptance; a read-only preflight
or successful image pull is not proof that a writer completed.

The Dec 4 15:10 CST old-image run failed during shared preflight, with no completed
account-days and only its first account's window saved. The new per-account
migration intentionally rejects unattributable legacy preflight failures. Inspect
that exact state and obtain a guarded recovery plan before starting a new writer;
do not clear the checkpoint or forge a `current_account_day` to pass migration.
Migration permanently fences old singleton workers as `account_scoped`: pinning
`19794a3` back afterward cannot resume imports. Keep all formal schedules enabled;
do not suspend them or clear the fence as a rollback shortcut.

## Azure account-default release — 2026-11-09

Only `sync-azure-warehouse-summary` advances to application
[ee-apps #875](https://github.com/PingCAP-QE/ee-apps/pull/875), merged as
`20e7d9e7042d12eea0268889066fd03e0fca33ab`. AWS and every other CronJob retain
their existing images, schedules, source identities and suspension/Flux holds.

- Release: [run 42588674762, attempt 2](https://github.com/PingCAP-QE/ee-apps/actions/runs/42588674762/attempts/2).
- Verified tag: `v2026.11.8-1-g20e7d9e`.
- Verified amd64 + arm64 manifest digest:
  `sha256:d1df62338074852d0c8b828ee1835a4f69d6b22b5e6dda37f7a1feeebc7a4694`.
- Attempt 1 was green but its push was canceled and neither release tag existed;
  attempt 2 completed both platform pushes and published the verified manifest.
- This enables explicit same-account `{}` TCMS default allocations with non-NULL
  owners, including allocation `1030863` for the Azure subscription above.
- Application validation: 742 tests passed, 91.82% total coverage; the independent
  DeepSeek review/fix/verification loop has no open issues.
- This image-only release does not backfill history. After rollout, the approved
  account-scoped historical refresh from 2026-09-01 must run separately through
  the latest imported usage date, in sequential in-GKE batches, preserving all
  four monetary fields and verifying owner/service/project and native publication.

## Migration checks — 2026-10-30

- Application tests: 705 passed / 91.82% full line coverage; 168 focused
  source/runner/vendor tests / 95.51% combined statement+branch coverage across
  four affected runtime modules. The requested Codex → pi-DeepSeek review loop
  finished round 1 CLEAN with no findings. Source-freeze/failure policies unchanged.
- Pre-merge branch-image (`7e7ccd86`) **read-only** GKE Jobs completed successfully:
  `cost-wh-simple-preflight-aws-20261030-1336` and
  `cost-wh-simple-preflight-azure-20261030-1336`.
- The discovery raw controls are reused for the five-day window: actual source
  queries decreased from 15 to 10 across all five accounts (AWS 8, Azure 2).
  Duplicate guard/audit calls and SQL text replacement were removed without
  removing per-write snapshot checks or active-publication verification.
- All five identities validated October 25–29. Maximum query estimates/actuals:
  AWS 991,309,371 bytes, Azure 132,416,142 bytes; both below 2 GiB.
- Independent before/after SELECT snapshots were identical for summary facts,
  attribution, native publication pointers, registry and both routine job states.
  These are branch-image dry-run results, **not** runtime validation of the merged
  main-release digest or writer/publication validation.
- At the 2026-10-30 checks, the mounted-worker routes were enabled and successful.
  Earlier normal runs repaired all five identities through October 29 without a
  separate backfill. No new-image writer or CronJob switch is implied here.

## Initial migration switch and recovery (historical)

1. The application PR is merged; complete ops review and obtain explicit merge
   authorization before deployment.
2. Before reconciliation, verify neither old warehouse job is active and preserve
   every legacy-source migration/Flux hold. Do not overlap old/new writers. Any
   manual cutover must target only these two CronJobs, not the held component.
3. Verify the live templates use the pinned image and application command. The
   Azure template's old mounts are owned by `kubectl-client-side-apply`, not Flux:
   a server-side adoption dry run **retains** them even though this manifest has
   none. After the image/command switch is approved and no old pod is active,
   remove only those legacy fields (check they still refer solely to `worker`):

   ```bash
   kubectl --context gke_pingcap-testing-account_us-central1-c_prow -n apps \
     patch cronjob cost-insight-sync-azure-warehouse-summary --type=json \
     -p='[{"op":"remove","path":"/spec/jobTemplate/spec/template/spec/containers/0/volumeMounts"},{"op":"remove","path":"/spec/jobTemplate/spec/template/spec/volumes"}]'
   ```

   This is a one-time adoption step, not a new scheduler/worker. AWS mounts are
   already Flux-owned and their removal was verified by server-side dry run.
   Confirm both templates have no mounts, then remove the leftover manually
   deployed Azure worker ConfigMap only when no live/running pod references it.
   No cleanup patch or ConfigMap deletion has been executed during PR preparation.
4. Inspect the first normal application run: five sequential verified days per
   account, final 100% state, and all-four-money native publication conservation.
   Do not assume read-only preflight proves writer success or launch a backfill
   merely because the implementation moved into the image.

Existing `cost_job_state` keys `sync_aws_warehouse_daily` and
`sync_azure_warehouse_daily` preserve admission/failure protection across migration.
A running/failed state blocks another writer without automatic replay. Inspect
its exact account/day and uncertain effects before an explicitly approved repair
or latch release. Retain Job logs and state evidence.

The historical rollback instruction to suspend the affected warehouse CronJob is
superseded: keep formal schedules enabled; suspension does not clear the fence or
latch. Do not undo validated facts, broaden old-source coverage, or clear its latch.
Simply pinning the old image cannot work: it does not contain the new CLI.
