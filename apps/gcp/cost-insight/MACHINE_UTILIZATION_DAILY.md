# AWS EC2 / Tencent machine utilization daily jobs

## Scope and activation state

Desired GitOps state: **Tencent enabled; both AWS phases suspended pending
investigation**. Tencent machine history is complete through **2026-12-13 Beijing
time**; the approved Tencent change enables only its recurring daily schedule,
not another historical replay. AWS activation still requires separate approval
after investigation. This configuration change does not manually apply resources,
change cloud permissions, modify existing billing jobs, or enable Pod collection.
All three CronJobs use `Asia/Shanghai` and pin the source-probed official
`v2026.12.13-21-gc41b4aef` image and immutable digest.

| Job | Beijing schedule | Target | Identity |
| --- | --- | --- | --- |
| `cost-insight-tencent-machine-daily` | 19:00 | D-3, then failed/empty D-4 | existing `ci-dashboard` + Tencent secret |
| `cost-insight-aws-ec2-daily-plan` | 20:00 | D-3 | existing `ci-dashboard` BQ identity |
| `cost-insight-aws-ec2-daily-work` | 20:05 | same successfully planned D-3 | existing `cost-insight-ec2-reader` + AWS token |

`machine-daily.py` is mounted from a hash-named ConfigMap, not installed over the
image. The separate Tencent profile is copied exactly from the source-probed
machine-only profile (account `100050658403`, Beijing/Hong Kong CVM, Beijing
`cls-9zpon9y1` native nodes, Pod collection off). Existing registry settings are
neither reconfigured nor enabled. The profile must still match that registry.

## Tencent: never replace a successful day

Success is the existing native import's atomic `imported_days` registry entry,
not an inference from row counts or non-NULL CPU. A marked day with facts is
skipped **without re-reading billing/Monitor or replacing any metric**, including
on D-4. An unmarked empty day can be imported; unmarked existing facts or a marked
day with no facts stop that day for investigation. D-3 and D-4 remain independent:
one error produces exit 2 but does not undo the other day's successful commit.
The source read does not hold a database lock. Immediately after the native writer
begins its transaction and locks the existing V3 account guard, a connection-local
adapter rechecks `imported_days` and all account/day facts in that same transaction.
If another writer committed during the cloud read, either marker or any fact now
causes a refusal/rollback (exit 2 for that day), preserving the entire committed
row unchanged. An unverified write is also rejected if the expected native locked
gate was not reached. These hooks never attach to another importer's connections.
No dates older than D-4 are retried automatically.

This intentionally gives up the upstream default's unconditional rolling
replacement: a committed day with missing metrics is still a successful imported
day, so it is not revisited for late measurements/late bills. A source failure
that leaves no committed day is retried the following evening as D-4. Further
repairs require an explicitly approved single-day operation. The daily wrapper
has no force/replacement option and does not change the existing writer's rules.

Before an empty day's first import, `refresh_machine_capacity` calls the **real
unmodified `store.maintain`**, not a copy of its statistics/health rules and not a
synthetic `maintenance_at`. In every maintenance transaction, after acquiring
the V3 account guard, it proves:

- no Tencent Pod contexts or workload facts exist;
- every Tencent task is a terminal machine checkpoint (`done` or `expired`).

It also fences SQL mutations: only the normal guard update and the native
account-scoped deletion of selected expired terminal machine checkpoints are
allowed. Nonexpired terminal checkpoints remain untouched. Pod/nonterminal task,
context/workload or unexpected DML stops the run before such data can be changed.
Other accounts and machine facts cannot be mutated by this maintenance wrapper.
The native four-table row counts, physical table/index bytes (including shared
AWS/Azure bytes), freshness checks, limits and pause/recovery hysteresis remain
unchanged. It does not turn off a pause or fabricate a healthy statistic.

The initial preflight reported 475 Tencent terminal machine checkpoints, 447
already expired and 28 expiring on December 17–23. This is a dated probe result,
not a hardcoded deletion list or a current pending-cleanup count. The approved
Tencent daily enablement retains only the guarded machine-checkpoint expiry
policy above. There is no Pod cleanup fallback. If Pod history or unfinished
tasks later appear, stop and request a separate decision; do not weaken the fence
or manually reset the guard.

D-3 and D-4 lazily share one native TencentReader, retaining the original total
**2,000 request attempts / 1 GiB response budget per Cron execution**, not one
budget per day. A skipped successful day creates no reader; budget exhaustion on
D-4 leaves D-3's committed result intact and fails D-4 without resetting limits.
CPU/memory means, provider peaks, billed whole minutes, API bounds and missing
versus zero semantics remain those of the existing native importer. Its
`observed` counts count returned means; they are not a guarantee every stored
metric has a peak/positive billed minute. Successful SQL readback proves the
source inventory was stored, not that every machine was measurable.

## AWS: isolated planner and direct date worker, no Kafka

Only account `946646677266`, `resource_class=ec2`, empty cluster, CPU. The planner
reads the existing raw CUR in `pingcap-testing-account`, location `US`; do not
substitute the warehouse billing identity/table. A native BQ dry-run must report
at most 3 GiB before the one uncached actual query, also hard-capped at 3 GiB.
The published implementation validates source progress, dates and 1–5,000 IDs.
This is a per-query cap, not an aggregate billing quota. Do not independently
rerun a same-day query beyond the separately approved source budget.

The planner has no AWS token/environment. The reader has no BQ project or GSA
binding: it uses only the dedicated KSA, the existing
`arn:aws:iam::946646677266:role/CostInsightEc2CpuReader` and a rotating,
`sts.amazonaws.com`-audience token. The original reader verifies STS account and
queries CloudWatch. Both phases use the existing DB SecretRef; no credentials are
included in manifests or diagnostic output. These phase boundaries do not claim
an audit of all pre-existing IAM/SQL permissions.

`aws-ec2-utilization-daily-state/current.json` is a small app-owned handoff:

1. Before claiming, reject an unfinished predecessor, duplicate/backward date,
   invalid inventory or failed BQ read. Read-only discovery precedes CAS.
2. Claim `planning` using ConfigMap resourceVersion, then use the original
   `plan_ec2_day` transaction to seed facts/checkpoints. Record count + exact
   sorted `(region, instance)` hash and verify stored facts/tasks before `ready`.
3. Worker waits read-only for this date's `ready`, for at most 20 minutes. It does
   no DB/cloud collection while waiting. Missing/old/unsettled/future evidence or
   timeout cannot be treated as a successful day.
4. Claim `working`; drain the original direct date worker in batches of **10**,
   at most **500 calls** for the unchanged 5,000-machine cap. Dispose only this
   Job's idle SQL pool before the first batch and after each acknowledged,
   validated batch (including the final partial batch). Native calls return all
   their connections before disposal; checked-out transactions are not killed.
   Continue only for unattempted pending work with progress. No next batch starts
   after the **3-hour collection budget**; an in-flight batch is not interrupted
   by this check. Retry, missing CPU, fencing, ignored tasks, DB exception,
   wrong inventory or no progress stops immediately. There is no SQL/transaction
   replay, automatic provider retry loop or Kafka dispatch; completed checkpoints
   remain committed and uncertain `working` state still requires reviewed recovery.
5. Exact fact/task identity sets and day windows must match the fresh CUR count
   and hash, every task must be `done`, and every CPU average/peak pair valid
   (including `(0,0)`). Only then publish `done`.

There is no takeover of an uncertain `planning`/`working` record. Failed/unknown
runs need investigation and a separately reviewed date-scoped recovery before
state is advanced; **never clear state or done checkpoints just to unblock the
next schedule**. If missed schedules precede the next new day, no automatic
historical catch-up is performed. Archive the date gap independently.

The planner's `ready` CAS is its last mutation, so the worker can ignore that
specific planner Job's exiting Pod tail when doing load avoidance. It cannot
ignore another active cost writer. If the worker itself is already nonterminal
when a delayed planner starts, conservative avoidance can stop the planner;
that is an explicit failed day, not permission to bypass load checks.

The state CM is metadata-only in Git, Flux SSA `Merge`, prune disabled. Never add
Git-managed `data`, generators or a replacement CM. Only named-CM `get/patch` and
namespace Job `list` are added; no create/delete, Secret access or Job mutation.
CAS failure or unconfirmed persistence stops the attempt. Single-record state
and Job history are not durable audit archives.

AWS `cpu_percent_sum` holds its native daily average directly. Billing minutes
are an observation-duration approximation, **not a CPU denominator or measured
CloudWatch coverage**. Unknown duration does not invalidate measured CPU. Memory
stays absent. Replanning does not remeasure completed CPU or remove known IDs.

## Load avoidance, deadlines and operations

All three use `Forbid`, no Job/process retries, 10-minute scheduling deadline,
14-day TTL and five successful/failed histories. Execution deadlines are **one
hour for Tencent**, **30 minutes for planner**, and **4 hours for the AWS reader**
(including its 20-minute planner wait). The reader stops starting collection
batches after 3 hours, leaving nominal allowance for waiting, startup and final
whole-day verification before the hard Job deadline. Pending is not a successful
run. Job deadlines are not extended on delayed start.

The AWS change follows the December 16 production backfill: large native batches
stopped on two dates with DB disconnects (one confirmed errno 2013 on SELECT),
while ten-task calls plus idle-pool disposal completed 416/416 with independent
verification. This is a measured mitigation, **not proof of the physical failure
cause or a guarantee against future disconnects**. Operational evidence is in
`ee-apps/_artifacts/util-aws-1612/backfill/day.py`,
`r4-supervised-stream.jsonl` and `second-day-verify-r4.jsonl`.
At the observed approximately **1.7 seconds/machine**, 870 machines need about
25 minutes; 5,000 need 8,500 seconds (142 minutes), so a one-hour Job cannot cover
the admitted maximum. The three-hour collection allowance gives roughly 27%
margin over that 5,000-machine extrapolation, and the four-hour Job adds room for
wait/verification/latency. This is not an upper-bound runtime prediction: slower
source/SQL calls can still exhaust the budget or hard deadline. No uncertain
write is replayed to meet the schedule.

A late AWS reader can now run from 20:15 through 00:15 Beijing time. The target day
is fixed before collection and never rolls to a different date at midnight.
Projected Kube/AWS token files continue rotating; clients reread those paths.
The longer job may overlap later billing schedules (including F04/weekly jobs):
one-way startup avoidance is unchanged, not a lock covering future starts.
Do not enable overlap or assume the longer deadline grants it; review the actual
load window before activation. A timed-out/partial day remains nonterminal until
an explicitly reviewed recovery, not automatic replay or a false whole-day PASS.

Before starting DB/cloud work, a namespace Job list must succeed and show no
other nonterminal cost Job (including Pending/manual rebuilds). Known cost labels,
rebuild labels and cost/backfill naming prefixes are checked. A busy/unknown
result exits 2 without starting collection; no existing job is suspended/killed.

**This is single-direction avoidance, not global mutual exclusion.** A different
writer may start after the check, and unlabeled/unknown-name manual writers are
not discoverable from these conventions. Azure daily can run until 22:15, so
19/20 o'clock is not a guaranteed idle window. Long-running Azure or billing work
can cause a daily skip/failure. Do not claim strict serialization or silently
move schedules; it would require all writers to participate in a separate plan.

For later activation/reactivation, separately recheck relevant SecretRefs,
profile/registry equality, schema, effective BQ/AWS/Kubernetes permissions, CM
state, available node resources, current heavy Jobs and actual TiDB guard/SQL
behavior with the maintenance and insert-only day wrappers. The earlier read-only
cloud probes alone do not prove deployment effects. Tencent's approved enablement
does not authorize unsuspending AWS: both AWS tasks remain paused pending
investigation and separate approval. Schedule changes do not authorize another
historical backfill.

Use the existing approved operator/alert channel to report failed or missing Jobs,
Pending Pods, a planner still not ready at 20:30, stale `planning/working`, unmatched
counts/hashes, missing source data, budget pauses and date gaps. On successful
completion archive day, image/script hashes, Pod/Job UIDs, terminal state,
counts/hash, source/SQL coverage and exit codes before the next rollover/history
expiry. This change does not provision new monitoring or archive infrastructure.

## Local verification

Use the pinned `ee-apps` `c41b4aef` Cost Insight Python dependencies/source and
pytest for behavior checks; do not run against an unrelated dirty working tree.
All fakes are at the cloud/Kubernetes/byte-statistics boundaries; SQLite runs the
real planner/store/native maintenance. This does not replace a TiDB runtime check.

```sh
# ART is outside the Git checkout; tools kustomize v5.8.1 / kubeconform v0.7.0.
kustomize build apps/gcp/cost-insight --load-restrictor=LoadRestrictionsNone > "$ART/rendered.yaml"
kubeconform -strict -ignore-missing-schemas -kubernetes-version 1.34.0 \
  -summary -verbose "$ART/rendered.yaml"
# Existing ExternalSecret requires its CRD schema for complete validation;
# the standard schema-only command reports that resource skipped.
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PINNED_COST_INSIGHT/src" \
  python -m pytest apps/gcp/cost-insight/tests -p no:cacheprovider \
  -o addopts='' --basetemp="$ART/pytest"
git diff --check
```

Tests also run an actual Kustomize render and assert the image, hashed mounted
script/profile, three schedules, Tencent-only enabled state, separate identities/tokens,
SecretRefs and narrowly declared RBAC. Ruby/Psych is used only to parse rendered
YAML in local tests, not by production Jobs. No Python/runtime dependency is added.
