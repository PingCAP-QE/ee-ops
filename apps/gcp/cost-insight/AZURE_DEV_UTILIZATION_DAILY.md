# Azure Dev UTC T-3 daily utilization

## Scope and default hold

**Both new CronJobs are suspended. This change is not an activation.** The pinned
`cost-insight-jobs:v2026.12.13-17-g5e1a84f4@sha256:36788a4341ed3107205661c30022990c3f25705ae45e25b1975654f591c727b1`
is an existing released image, not a release of `azure-utilization-daily`. Do not
unsuspend or manually instantiate these templates until it is replaced by an
independently accepted, published image pinned by digest in **both** templates.
Do not guess a future image tag.

- Every day at 18:00 Asia/Shanghai (10:00 UTC), publisher uses the existing
  `cost-insight-gcp-billing` SA for the single UTC day `UTC today - 3`.
- At 18:05, drain uses only the existing `cost-insight-azure-reader` SA for
  Azure collection. Profile is UTC, `replay_days=3`, existing Dev subscription
  `aaa5414d-7537-4e24-99bd-a7a841221810` and Azure WI identity from the s4 run.
- Published application commands are
  `cost-insight azure-utilization-daily --phase publish|drain --profile /run/config/azure-profile.json`.
  The application retains s4's three concurrent Azure reads, fill-missing-only,
  serial SQL/ACK and bounded message retry/bypass semantics. These are **not**
  process or Job retries. No automatic replay of uncertain publication/SQL/ACK.
- Dedicated topic/user `azure-dev-utilization-daily-v1`, group
  `azure-dev-utilization-daily-v1-workers`; one partition, three replicas,
  min ISR 2, delete policy, **30-day** time retention and no size-based expiry.
  No historical queue, group, progress CM or Kafka password is reused.
- Both schedules use `Forbid`, a 600-second scheduling deadline, `backoffLimit: 0`
  and `restartPolicy: Never`. Publish has a 1-hour execution deadline; drain has
  4 hours, including its wait. When the expected publisher has not arrived or is
  still publishing, drain may **only read state and wait for at most 65 minutes**
  from drain start. It must not claim/mutate state, collect Azure metrics, write
  SQL, or publish/consume Kafka during that wait. Once publication is ready,
  revalidate the expected UTC day and that any existing predecessor is settled
  before collecting.
  Timeout, invalid/failed state or uncertain writes fail closed; do not infer
  success or trigger another publisher. These bounds do not authorize automatic
  retries or catch-up of missed days.
  With timely Job-controller reconciliation, latest publish Job creation is
  18:10 and its 1-hour execution bound reaches 19:10; an on-time 18:05 drain's
  65-minute wait reaches that same bound. This is a maximum wait, not a guarantee
  that a publisher will become ready in time. The scheduling deadline limits Job
  creation, not Pod startup: a Pending Pod is an operational delay, and the
  application's wait timer starts at drain execution. Waiting does not extend
  the Job's active deadline; do not restart a Pod to reset the timer.

## State and privilege boundary

`apps/azure-dev-utilization-daily-state` is precreated with **no data**. The
application alone owns `current.json`, `recent.json` and bypass keys.
`recent.json` retains the previous day's settled record when `current.json`
rolls over; it must never replace or erase an unsettled predecessor. It is a
single-day handoff/audit record, not a durable history or proof that a missed day
was processed. On initial activation it may be absent until the first settled
record rolls over. Flux SSA `Merge` preserves application-owned fields; prune is
disabled so rollback does not destroy state.
Never add `data`, `binaryData` or a generator for this object to Git. The profile
is a separate non-sensitive ConfigMap mounted read-only at `/run/config`.

The new Role grants only `get,patch` on that one named apps ConfigMap to the two
existing SAs. No create/list/delete, Secrets or Jobs permission is added. Existing
SA grants remain unchanged (publisher already has other billing responsibilities).
Each Pod uses an explicit projected Kubernetes API token, namespace and cluster CA;
the reader separately projects an Azure-audience token. Both disable automatic SA
token mounting; the reader SA itself remains unchanged. `POD_UID` identifies the
attempt. The publisher has no Azure token or Azure client environment; the reader
has no BQ project environment or GCP billing SA. Both retain the existing SQL
Secret reference as in s4. This does not introduce new SQL/IAM permissions.

One dedicated SCRAM identity is shared by these two phases, as approved; it can
Describe/Read/Write **only** the literal dedicated topic and Read **only** the
literal dedicated group. There are no Create/Delete/Alter, wildcard-name, cluster,
transaction or legacy-topic ACLs. Phase separation is by command, KSA and cloud
identity, not two distinct Kafka identities. TLS/SCRAM uses internal port 9094
and the existing `apps/kafka-cluster-ca` CA managed by ci-dashboard; do not declare
a second owner for that CA Secret.

## Required preflight and activation (separate authorization)

The following are release/deployment prerequisites, **not actions performed by
this change**. Do not merge or activate until prerequisites and independent
review are satisfied; a merge/deployment needs its own explicit authorization.
No cloud resource, secret value, IAM binding,
external integration or live object was changed during implementation.

1. Release and independently verify the packaged daily CLI, including the mounted
   profile, fixed state CM contract, UTC single-day selection, unknown-write
   fail-closed handling, no cross-day overlap, stale-owner recovery, zero-inventory
   case, SQL identity/count/hash validation and committed=end postcheck. Verify
   the at-most-65-minute read-only wait for an absent/publishing expected day,
   timeout/failure behavior, and previous-day settled `recent.json` preservation
   across rollover. Replace both pinned images together while keeping
   `suspend: true`. Check image UID
   1000, read-only-root support, amd64 support, executable and bundled dependencies.
2. An authorized secret owner must provision **a new independently random value**
   in existing GCP Secret Manager key
   `gcp_cost_insight_azure_utilization_daily_kafka_password`. Never copy another
   Kafka user's password. The existing `ee-gcp-sm` reader must already be allowed
   to access this key/version; any missing permission is a separate approval,
   not a reason to broaden the workload SA. Keep values out of Git/logs/reports.
   Two ExternalSecrets use that same key to render separate local Secrets named
   `azure-dev-utilization-daily-v1-kafka` in `kafka` and `apps`.
3. Keep CronJobs suspended. Verify the secret store and **both ExternalSecrets
   Ready**, then KafkaUser Ready, KafkaTopic Ready with 1 partition/3 replicas and
   healthy ISR>=2. Confirm apps CA is current for the listener (CA rotation must
   follow the existing CA distribution process), dedicated identity authenticates
   via TLS/SCRAM, allowed literal topic/group actions succeed and unrelated names
   are denied. Do not retrieve credentials into a terminal/report to do this.
4. Verify existing GKE billing WI/BQ access, Azure federation for
   `apps/cost-insight-azure-reader` and Azure Metrics scope, SQL connectivity, node
   scheduling, CM existence and effective `get,patch` authorization for both SAs.
   Verify neither SA gained Jobs access through this change. No new federation,
   integration, GCP/Azure IAM, CA copy or SQL grant is authorized here.
5. Prove on an authorized representative environment that application patches to
   CM data survive Flux reconciliation and concurrent state CAS rejects an
   unexpected resourceVersion/owner. Offline rendering alone cannot prove this.
   Before first activation verify no active daily Pod, empty dedicated queue/group
   state and an untouched CM; if this is a resume, preserve and inspect all state
   instead. Old backfill queues must remain isolated; check there is no overlapping
   authorized historical writer for the target account/day.
6. Obtain explicit rollout/activation approval. Arrange on-call ownership and
   day-gap/unsettled/capacity alerts below, then change **both** suspend values to
   false through the approved GitOps path, outside the 18:00–18:15 window to avoid
   accidental immediate catch-up. Recheck the active image digest. Observe the
   first scheduled day end-to-end; Job completion alone is not acceptance.

## Daily checks, alerts and retention

These are required operator checks/alert conditions, **not newly provisioned
monitoring integrations**. Activation is blocked until a responsible owner and an
existing approved alert channel/check mechanism cover them.

- Page immediately on failed Jobs, invalid state or expired read-only wait.
  At 18:20 Shanghai, page for a missing expected-day publish or drain Job (their
  latest scheduled Job creation times are 18:10/18:15), or a Pod still Pending;
  allow scheduling observation margin.
  An active drain waiting read-only for publication is not a readiness failure
  by itself. The 600-second deadline intentionally leaves missed schedules for
  explicit investigation rather than running them under a different day.
- At 19:15 Shanghai, page if expected-day publication is still not ready (latest
  publisher execution deadline 19:10, plus termination/observation margin). At
  19:25, page if drain has not entered collection or settled and remains waiting
  or stuck at startup (18:15 scheduled Job creation plus 65 minutes and observation
  margin). Delayed Pod startup is itself alertable even if its application wait
  has not expired. Do not stretch the application wait to these alert times or
  retry publication. A completed Job without matching
  expected UTC day/inventory identity is a failure; no Job/empty state is not zero
  utilization.
- At 22:20 Shanghai, page for any unsettled state, active writer, count/hash mismatch,
  committed!=end, pending retry, SQL coverage gap, bypass, or missing expected-day
  terminal evidence. Compare inventory and SQL counts plus ARM and region|ARM
  hashes; match bypass separately. Check day continuity independently of the
  latest state: an unscheduled/missed day is not healed by tomorrow's T-3 run.
  After rollover, verify `recent.json` is the settled immediately preceding target
  UTC day (except initial activation), not a stale record masking a gap. The
  22:20 checkpoint is unchanged: the 4-hour drain deadline already includes its
  wait (nominal latest scheduled Job creation 18:15, execution bound 22:15).
  Controller/Pod startup delays do not suppress this operational alert.
- Each day archive sanitized `current.json`, `recent.json`, bypass records, Pod/Job UID,
  image digest, target UTC day, inventory/hash evidence, topic partition bounds,
  committed/end offsets, SQL postcheck, exit statuses and alert disposition to the
  team's approved durable incident/archive store. Capture at completion, before
  the next day's state rollover; Job TTL/history is not a durable audit archive.
  This document does not create a new external archive or grant write access.
- Track accumulated CM JSON size and bypass count. At **512 KiB** serialized data
  arrange archive/compaction; stop scheduling at **768 KiB** until an authorized
  maintenance procedure has archived and verified old terminal bypass records.
  Kubernetes ConfigMaps are limited to 1 MiB. Never delete current/unsettled records
  to make space; do not manually edit state schema or assume truncation is safe.
  No automatic bypass GC is introduced here.
- Monitor broker disk/partition bytes and oldest unacknowledged record age.
  `retention.bytes=-1` does **not** make retention unlimited: records expire after
  30 days (subject to segment cleanup). Page immediately on unsettled days, escalate
  at age 7 days, and require a reviewed recovery plan well before day 30. Trigger
  capacity intervention before any broker filesystem reaches 70% used (existing
  shared broker PVCs are 10Gi). Include all 3 replicas, segment overhead and other
  topics; no PVC expansion or retention change is part of this work.

An expired unconsumed range is data loss, **not an empty successful range**. Stop
both schedules and preserve state; compare log start/committed/expected bounds,
then get an explicit recovery decision within Azure source replay limits. Never
skip expired unsettled data, silently advance a day or regenerate unknown writes.

## Failure, rollback and recovery — do not reset

1. Suspend both CronJobs via the separately authorized operational/GitOps process.
   Suspension does not stop running Jobs: inspect the current owner/Pods first;
   do not launch a replacement while an old writer may remain alive. Do not
   terminate a writer without considering in-flight SQL/Kafka/CM writes.
2. Preserve CM resourceVersion/data, Pod UIDs, logs, partition bounds, offsets and
   SQL evidence. For uncertain publish, SQL, requeue or ACK, fail closed and use
   the application recovery contract plus explicit operator authorization.
   `backoffLimit: 0` is not an exactly-once guarantee; controller replacement,
   eviction or manual reruns still require state/owner fencing.
3. Revert only new workload/profile/image activation as appropriate. Keep state
   and topic (both are protected from Flux prune); explicitly retain the user,
   both credential ExternalSecrets and existing shared CA during any Git revert
   while diagnosis/recovery needs access. A full revert must not accidentally
   revoke credentials needed to settle the preserved queue.
4. **Never** delete/recreate the daily topic or CM, reset offsets, change group,
   copy historical progress, reuse old queues, clear bypass or republish an
   unknown range to get a green Job. Preserve the last accepted image digest;
   an old image without this CLI is not a runnable recovery path. No automated
   rollback, retry Job, backfill or source replay is added.

## Offline verification

Run `kubectl kustomize apps/gcp/cost-insight` and
`kubectl kustomize apps/gcp/kafka` (local build only, no cluster access), parse all
YAML with `yq`, and inspect rendered schedules, identity/token split, CM ownership,
RBAC and Kafka ACLs. CI's `scripts/validate_k8s_yaml.sh` additionally downloads
Flux schemas and invokes kubeconform; do not run its download step under an
offline-only authorization. Offline results do not prove live Secret readiness,
Kafka ACL enforcement, Flux SSA preservation or source/SQL correctness.
