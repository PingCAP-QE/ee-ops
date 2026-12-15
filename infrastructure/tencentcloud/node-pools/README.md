# Tencent application node lifecycle

`ci-worker` is for disposable CI agents. All persistent applications continue to
use the existing `compute-class: ee-application`; no extra application pool or
taints are introduced.

## Staged lifecycle change

The application pool disables periodic expiration (`expireAfter: Never`) while
retaining `WhenEmptyOrUnderutilized` consolidation after one hour. Application
PDBs, disruption annotations, replica placement and controlled maintenance
protect service availability. Disabling expiration does not disable all
consolidation, node repair or infrastructure maintenance.

Voluntary disruption is limited to one node at a time. A second budget temporarily
blocks `Drifted` disruption because changing `expireAfter` marks existing
NodeClaims drifted. This holds automatic template-driven replacement during the
migration. Do not set a forced termination deadline just to clear protected
single-replica applications.

These settings do not cancel existing deletion requests. Existing NodeClaims
retain their original `expireAfter: 168h`; neither the new NodePool expiration
setting nor the drift budget stops their inherited expiration. Monitor those
claims and replace their nodes through the application migration procedure.
New NodeClaims inherit `Never`.

## System pool ownership and capacity

The native system MachineSet `np-2gjjp0ux` is owned by the `ee-infra` resource
`tencentcloud_kubernetes_native_node_pool.system` in
`terraform/tencentcloud/tidb-cicd/modules/tke-cluster/node-pools.tf`.
The GCP-hosted Tofu controller automatically applies that stack every hour.
Direct cloud scaling is not durable: a temporary scale-up to three was reverted
to the declared two nodes by the next reconciliation.

At the 2026-12-15 preflight, each of the two 4C8G system machines had 3.92
allocatable vCPU and about 5.81 GiB allocatable memory. Current combined pod CPU
requests already totaled 4.4 vCPU. The remaining controller moves were estimated
to add another 1.45 vCPU. One surviving machine cannot fit that request total.

Keep the current `min_replicas: 2`, `max_replicas: 3`, `replicas: 2` with
autoscaling disabled for the initial staged migration. The two nodes provide
7.84 allocatable vCPU against approximately 5.85 vCPU requests after the planned
moves. A third node is a failure-headroom option, not a prerequisite for normal
operation; `ee-infra` PR #230 remains a draft pending peak-usage, memory and
replica-placement evidence. Recheck rollout surge, daemon overhead and service
availability before each batch. A surviving node's inability to fit every
requested replica does not by itself mean that every service becomes unavailable.
Keep operational snapshots outside Git. Any future capacity change must be
persisted in `ee-infra` and its controller-backed plan reviewed before merge.

## Placement and migration gates

Set explicit selectors in workload controller templates. Place infrastructure
controllers on `compute-class: system` and applications on
`compute-class: ee-application`; exclude necessary node DaemonSets from blanket
namespace mutations. Verify the rendered Helm selectors, not only the values.
For example, Kyverno 3.8.2's non-empty controller defaults override a global
selector, requiring explicit selectors for all four controllers.

First roll replicated stateless controllers in small batches, checking readiness
and service behavior after each. Plan Redis migration separately around actual
replication/failover capability. Do not drain CI nodes carrying running jobs to
move a few infrastructure pods; update those workloads and let CI finish.

For already-deleting application nodes:

- Move Flux and CoreDNS off the Jenkins production node before its controller.
- Migrate git-cdn one replica at a time. Retain the other replica's disruption
  protection until the replacement is Ready and actual clone/fetch succeeds.
  Account for existing connections and avoid concurrent Helm updates and node
  eviction. PDBs do not gate direct Pod deletion or controller rolling updates.
- Keep PVC zone affinity intact: Jenkins staging uses `ap-beijing-3`, production
  uses `ap-beijing-6`, and both git-cdn PVCs use `ap-beijing-8`. git-cdn also
  requires different nodes. Verify new-node capacity and CSI attachment before
  moving the next replica.
- Keep the watcher singleton; use a planned collection gap and verify every watch
  stream and DB write after restart. A fresh LIST cannot recover short-lived pods
  that disappeared entirely during the gap.
- Quiet Jenkins staging first, verify all running builds including Pipelines have
  drained, check backups, and migrate its controller/PVC. Verify agents and a
  build before scheduling the separate production maintenance window.

After each old node empties, verify its Node, NodeClaim, Machine, VolumeAttachments
and temporary disks are released. Do not remove finalizers to hide cloud failures.

## Releasing the temporary drift hold

Remove the zero-node `Drifted` budget only in a separate reviewed maintenance
change after the protected services have migrated, node expiration settings and
backups have been checked, and there is replacement capacity in each required
zone. Retain the one-node voluntary disruption budget and monitor availability
through the resulting replacement process. Do not leave the drift hold in place
as a substitute for security patching.

## Rollback

Reverting the NodePool settings does not undo deletions already in progress or
restore expiration settings on existing NodeClaims. Review the inherited settings
and drift implications before reverting. Keep service protections and migration
capacity until the workload has been verified on its destination node.
