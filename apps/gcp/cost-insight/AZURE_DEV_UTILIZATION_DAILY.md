# Azure Dev UTC T-3 daily utilization

## Scope and default hold

**Both CronJobs remain suspended; this is not an activation.** The pinned
`cost-insight-jobs:v2026.12.13-17-g5e1a84f4@sha256:36788a4341ed3107205661c30022990c3f25705ae45e25b1975654f591c727b1`
lacks the daily CLI. Before use, replace it in both templates with the same
independently accepted, published digest; do not guess tags or manually run these templates.

- At 18:00 Asia/Shanghai (10:00 UTC), publisher selects the single day `UTC today - 3`
  using existing `cost-insight-gcp-billing`; at 18:05 drain collects Azure using
  existing `cost-insight-azure-reader`. Profile: UTC, `replay_days=3`, Dev subscription
  `aaa5414d-7537-4e24-99bd-a7a841221810`, existing s4 Azure WI identity.
- CLI: `cost-insight azure-utilization-daily --phase publish|drain --profile /run/config/azure-profile.json`.
  Three concurrent Azure reads, fill-missing-only, serial SQL/ACK and bounded
  message retry/bypass retain the s4 contract in
  `ee-apps/cost-insight/docs/azure-utilization-backfill.md`; no process/Job retry or automatic backfill.
- Dedicated topic/user `azure-dev-utilization-daily-v1`, group
  `azure-dev-utilization-daily-v1-workers`: 1 partition, 3 replicas, min ISR 2,
  delete policy, 30-day retention, no size-based expiry. Never reuse historical
  queues, groups, progress or passwords.
- Both use `Forbid`, scheduling deadline 600s, `backoffLimit: 0`, `restartPolicy: Never`.
  Publish execution deadline is 1 hour; drain is 4 hours **including** its wait.
  If the expected publisher is absent/publishing, drain only reads state for at most
  **65 minutes** from execution start: no claim/mutation, Azure collection, SQL or Kafka I/O.
  An older settled record may be observed while waiting; revalidate the expected day
  and predecessor settlement before collection. Invalid/failed state or timeout stops the run.
  With timely controller reconciliation, latest publish/drain Job creation is 18:10/18:15;
  latest publish execution bound is 19:10, also an on-time drain's wait limit.
  Scheduling deadline limits Job creation, not Pod startup; Pending is alertable.
  Delayed startup does not extend active deadlines or authorize restarting the wait.

## State, missed dates and privilege boundary

Publisher completes **read-only discovery and validation before CAS claim**;
BQ read failure produces neither messages nor a claim. A new target may cross
untriggered dates only when the last real execution is `settled` and broker
`committed=end` equals that execution's **known terminal offset**. Duplicate or
backward dates, any unsettled predecessor or uncertain publication/SQL/requeue/ACK
still stop execution; no takeover or automatic replay is allowed.
For a permitted gap, report only `azure_daily_gap(previous_day, day, missed_days)`:
`missed_days` is an integer calendar-day difference minus one. Report/archive the
missing dates; do not automatically backfill them or call them processed.

`apps/azure-dev-utilization-daily-state` starts without data; only the application
owns `current.json`, `recent.json` and bypass keys. On rollover, `recent.json` is
**the last actually settled execution**, not necessarily yesterday; it may be absent
until the first rollover. It must never erase an unsettled predecessor and is not
a durable history or evidence that missing dates ran. Flux SSA `Merge` and disabled
prune preserve state: never add Git-managed `data`, `binaryData` or a generator.
The separate non-sensitive profile remains read-only (`0444`).

Only named-CM `get,patch` is added for the two existing SAs; no create/list/delete,
Secrets or Jobs grants, new SQL/IAM/federation permissions or SA changes. Explicit
Kubernetes API token/namespace/CA projections and `POD_UID` fence attempts; automatic
SA token mounting stays off. Publisher has no Azure token/client environment;
reader has its separate Azure-audience token, no BQ project environment or billing SA.
Both retain the existing SQL Secret. Non-root/read-only-root security remains intact.
One dedicated SCRAM identity serves both phases, with literal-topic Describe/Read/Write
and literal-group Read only: no wildcard, cluster, transaction, legacy or administrative
ACLs. Phase isolation is by command/KSA/cloud identity, not separate Kafka users.
TLS/SCRAM uses internal 9094 and existing ci-dashboard-owned `apps/kafka-cluster-ca`;
do not add a second CA owner or expose credentials in terminals/logs/reports.

## Preflight and activation — separate authorization

These prerequisites are not performed by this change. Merge, deployment and activation
each need explicit authorization; keep both schedules suspended through steps 1–5.

1. Release and independently accept the packaged CLI/profile/state contract, UTC T-3,
   read-only discovery before claim (including BQ failure), gap rules above, 65-minute
   wait/timeout, owner/CAS fencing, zero inventory, SQL identity/count/hash validation,
   bypass and `committed=end` postcheck. Verify rollover preserves the last real settled
   record, without takeover of unsettled/uncertain writes. Replace both image digests;
   verify UID 1000, read-only-root, amd64, executable and dependencies.
2. Secret owner provisions a **new independently random** GSM value at
   `gcp_cost_insight_azure_utilization_daily_kafka_password`; never copy another user's
   password. Existing `ee-gcp-sm` access must suffice; missing permission needs separate
   approval. Two ExternalSecrets render `azure-dev-utilization-daily-v1-kafka` locally
   in `kafka` and `apps` from this same key.
3. Verify store and both ExternalSecrets Ready, then KafkaUser/Topic Ready, topology
   above and ISR>=2. Test TLS/SCRAM, allowed literal actions and denial of unrelated
   names without exposing credentials. Verify current listener CA; use existing rotation process.
4. Verify billing WI/BQ, reader Azure federation/Metrics scope, SQL connectivity, node
   scheduling, CM existence and effective get/patch for both SAs; neither gains Jobs access.
   In an authorized representative environment prove Flux preserves app-owned CM data
   and CAS rejects unexpected resourceVersion/owner. Offline rendering cannot prove these.
5. First activation requires no active daily Pod, empty dedicated queue/group and
   untouched CM; on resume preserve/inspect existing state instead. Isolate old queues
   and rule out overlapping authorized historical writers for the target account/day.
6. Obtain rollout approval and assign the on-call/alert/archive responsibilities below.
   Through approved GitOps, set both suspend values false **outside 18:00–18:15** to
   avoid immediate catch-up, recheck digests and observe the first scheduled run end-to-end.
   Job completion alone is not acceptance.

## Daily checks, alerts and retention

Activation requires a named responsible operator, an existing approved alert/check
channel and durable archive destination. This change provisions no monitoring/archive
integration or access. All checkpoints below are Asia/Shanghai; startup/controller
latency never suppresses alerts or extends execution/wait limits.

- Page immediately for failed Jobs, invalid state or expired wait. At **18:20**, page
  for missing expected-day publish/drain Jobs or Pending Pods (latest creation 18:10/18:15).
  An active read-only wait alone is not failure; no Job/empty state is not zero utilization.
- At **19:15**, page if publication is not ready (19:10 execution bound plus margin);
  at **19:25**, page if drain has not entered collection or settled and is waiting/stuck
  at startup. Do not extend the 65-minute wait or retry publication to meet these checks.
- At **22:20**, page for unsettled state/active writer, count/hash mismatch, committed!=end,
  pending retry, SQL gap, bypass or missing expected-day terminal evidence (latest drain
  execution bound 22:15). Match UTC day/inventory identity, SQL counts, ARM and region|ARM
  hashes; account for bypass separately. Check calendar continuity independently and report
  gap events; `recent.json` must match the last actual settled run, not an assumed yesterday.
- Responsible operator archives sanitized current/recent/bypass records, Pod/Job UIDs,
  digest/day, inventory/hash evidence, partition bounds, committed/end offsets, SQL postcheck,
  exit statuses and alert/gap disposition **at completion, before next rollover**.
  Job TTL/history and the two CM records are not durable audit storage.
- Track serialized CM JSON size and bypass count: at **512 KiB**, arrange archive/compaction;
  at **768 KiB**, stop scheduling until authorized maintenance archives/verifies old terminal
  bypass records. CM limit is 1 MiB; never delete current/unsettled data, hand-edit schema
  or assume truncation safe. No automatic bypass GC.
- Monitor broker disk/partition bytes and oldest unacknowledged age. `retention.bytes=-1`
  is not unlimited retention: records expire after **30 days** subject to segment cleanup.
  Page immediately on unsettled days, escalate at **7 days**, plan reviewed recovery well
  before day 30. Intervene before any shared 10Gi broker filesystem reaches **70%** used,
  including 3 replicas, segment overhead and other topics; no PVC/retention change here.

## Failure, rollback and recovery — do not reset

1. Through separately authorized operations/GitOps suspend both schedules. Suspension
   does not stop running Jobs: inspect owners/Pods and in-flight writes before termination;
   never launch replacements or take over while settlement/writer safety is unresolved.
2. Preserve CM resourceVersion/data, UIDs/logs, partition bounds/offsets and SQL evidence.
   Uncertain writes fail closed pending explicit recovery authorization; `backoffLimit: 0`
   is not exactly-once protection against controller replacement, eviction or manual reruns.
   Expired unconsumed ranges are **data loss, not empty success**: compare log-start,
   committed and expected bounds; obtain a recovery decision within Azure replay limits.
3. Revert workload/profile/image activation only as appropriate. Preserve prune-protected
   state/topic and explicitly retain user, both credential ExternalSecrets and shared CA
   while recovery needs access. Keep the last accepted digest; the old non-CLI image cannot recover.
4. Never delete/recreate topic/CM, reset offsets/change group, copy old progress, clear
   bypass, skip unsettled/expired data or republish unknown ranges to make a Job green.
   No automatic rollback, retry Job, historical backfill or source replay is introduced.

## Offline verification

Run `kubectl kustomize apps/gcp/cost-insight` and `kubectl kustomize apps/gcp/kafka`,
parse with `yq` and inspect schedules, identities/tokens, CM ownership, RBAC and ACLs.
CI's `scripts/validate_k8s_yaml.sh` downloads Flux schemas and runs kubeconform; its
download step is outside offline authorization. Local builds do not prove live secrets,
ACL enforcement, Flux/CAS behavior, source values or runtime acceptance.
