# Moving a singleton TKE Jenkins controller

Use one approved maintenance window per controller. Start with staging.
The controller and reservation select `compute-class: ee-application`.
The reservation also selects the bound PVC's CBS zone. Check the actual
NodeClaim for readiness and `expireAfter: Never` regardless of pool name.
Changing the pool or restarting the JVM cannot undo a pending NodeClaim
deletion. Keep the controller PDB, drift hold and Karpenter finalizers intact.
The separate dashboard watcher has its own lifecycle.

## Before downtime

1. Wait for Flux and the HelmRelease to be Ready. Inspect both the running
   Pod and **all** changes in the update revision (including plugins). Confirm
   one replica, `OnDelete`, retained PVC, zero permitted voluntary evictions
   and that automatic CPU writes are paused. OnDelete holds template changes
   until replacement, including recovery after an unexpected Pod loss. A
   partition of 1 would recreate ordinal zero at the old revision.
2. Check the storage backup and restore path. Verify the controller PVC is
   Bound. Check the pool and available TKE quota. The following command can
   provision a billed instance. The reservation expires after 30 minutes.
   It mounts no volumes and has no Jenkins service labels. Do not proceed
   on a failed check or with insufficient time left.

```sh
name=jenkins-staging  # use jenkins only in the production window
k() { kubectl --context tke-pingcap-cicd -n jenkins "$@"; }
capacity() { python3 scripts/tke_jenkins_capacity.py "$name" "$1"; }
capacity render > "$name-capacity.json" && k create -f "$name-capacity.json"
k wait --for=condition=Ready "pod/$name-capacity" --timeout=10m
capacity check
```

3. Confirm the candidate has enough actual CPU headroom for bursts (at
   least 16 vCPUs for production). Check the CBS zone, readiness and
   non-expiring claim. The reservation checks scheduling at peak request,
   without claiming the volume or guaranteeing placement after release.
4. Use Jenkins **Prepare for Shutdown**. Wait for zero running Pipelines,
   including suspended runs, zero occupied executors and no pending launches.
   Verify a restorable backup and record the old node, Pod UID, volume and
   image. Repeat `capacity check` immediately before the handoff. If any
   precondition fails, cancel quiet mode and clean up only the reservation.

## Controlled handoff

Release the reservation with `k delete pod "$name-capacity"`. Confirm the
candidate is still schedulable and the old node is draining. In staging a
healthy existing node can be reused. A same-zone placement test alone is
not proof that the controller moved. Replace the drained singleton Pod once
using its recorded UID as the delete precondition and its normal termination
grace period. This direct maintenance action causes downtime and bypasses
the eviction API. Do not scale the StatefulSet to zero or remove the PDB.

Wait for a **new UID**, the original PVC to reattach, startup and readiness.
Run `capacity verify`, compare the new node with the old one and check
that the drained node and claim disappear if Jenkins was the last blocker.
Check the Jenkins login page, cancel quiet mode if necessary and run an
agent smoke build. Verify executor reservation release and GC before enabling
CPU writes. Delete any expired reservation Pod. Do not remove the shared
drift hold as part of this procedure.

If startup stalls, inspect scheduling, volume attachment, init logs and
events before any further replacement. Never force a second writer onto the
disk. Revert a broken template via Git, confirm Flux has applied it, then
replace the failed Pod under the same gate. Use the backup only if required
for data recovery. An expired node is not a rollback target.
