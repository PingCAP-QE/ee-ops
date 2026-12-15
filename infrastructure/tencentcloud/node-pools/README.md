# Tencent application node placement

`ci-worker` is for disposable CI agents. `ee-application` is for ordinary
application capacity. `ee-application-stable` is an on-demand destination for
protected services that need an operator-controlled maintenance window.

## Stable pool

The stable pool uses the existing `TKEMachineNodeClass/ee-application`, so it
inherits its security group, system disk and subnet selection. It disables
periodic expiration and only consolidates empty nodes after ten minutes. It
does not configure a forced termination deadline. NodeClass changes and other
disruption causes still need review; `expireAfter: Never` does not replace node
patching or application backups.

The initial pool limit is 64 vCPU / 256 GiB, with individual machines limited to
16 vCPU / 64 GiB. This leaves room for the initial protected applications and
controlled replacement capacity without allowing CI-sized machines. Limits
are provisioning caps, not reserved capacity or a strict billing ceiling.

Applications opt in with:

```yaml
spec:
  template:
    spec:
      nodeSelector:
        compute-class: ee-application-stable
```

The ordinary pool has weight 10 and the stable pool has weight 1. This prefers
the ordinary pool when a pod matches both. Weights are a provisioning preference,
not scheduling isolation: without taints, an unconstrained pod can still land on
an existing stable node or use the lower-weight pool as fallback. Application
templates and admission validation must provide the placement constraints.

## Rollout gates

Adding this pool does not change application templates, evict existing pods or
cancel nodes already being deleted. Merge and let Flux reconcile the
infrastructure layer, then check:

```bash
kubectl --context tke-pingcap-cicd get nodepool ee-application-stable
kubectl --context tke-pingcap-cicd get tkemachinenodeclass ee-application
```

Both resources must be Ready before provisioning probes or changing workloads.
An empty pool does not prove that a particular machine type is currently
available in every zone. Before migrating PVC-backed services, use temporary
placement probes to verify provisioning in each required zone, then clean up
the probes and verify empty-node consolidation. The initial services require
`ap-beijing-3` (Jenkins staging), `ap-beijing-6` (Jenkins production) and
`ap-beijing-8` (both git-cdn PVCs). git-cdn additionally requires two distinct
nodes. Keep PVC zone affinity and application anti-affinity intact.

Before opting in a workload, update
`apps/tencentcloud/cluster-policies/make-application-pods-run-on-low-cost-nodes.yaml`
to preserve an explicitly selected stable compute class. Its current mutation
unconditionally assigns `ee-application` in the matched namespaces, including
`jenkins` and `ee-cd`; changing only the controller template would be overwritten
when its pods are admitted.

Migrate application replicas in separate changes with health checks between
steps. Do not remove protection from both git-cdn replicas together. Jenkins
controllers require a build-drain and maintenance window; the singleton watcher
requires an explicit collection-gap plan. Leave existing PDBs and disruption
annotations in place until the corresponding migration step.

After all workloads have left an old node, verify its Node, NodeClaim, Machine,
VolumeAttachments and temporary disks are released. Do not remove finalizers to
make a blocked cloud operation appear complete.

## Baseline before system-component migration

At the 2026-12-15 preflight, the two `compute-class: system` machines each had
3.92 allocatable vCPU and about 5.81 GiB allocatable memory. Existing pod CPU
requests totaled 4.4 vCPU across them, before moving the remaining controllers.
One surviving node cannot fit even those existing requests. Increase or resize
system capacity and verify placement and failure headroom before moving Flux,
CoreDNS, Kyverno or certificate/secret controllers there.

The system MachineSet `np-2gjjp0ux` is owned by the `ee-infra` Terraform resource
`tencentcloud_kubernetes_native_node_pool.system` in
`terraform/tencentcloud/tidb-cicd/modules/tke-cluster/node-pools.tf`.
The GCP-hosted Tofu controller applies that stack automatically every hour.
A direct TKE scale-up to three nodes was reverted to the declared two nodes on
the next reconciliation. Persist both `native.replicas` and
`native.scaling.min_replicas` as three in `ee-infra` before relying on this
capacity. Its autoscaling remains disabled. Verify three Ready system nodes,
controller placement, runtime memory usage and one-node failure headroom before
migrating system components.

Keep node and workload snapshots outside Git, and remeasure actual usage,
requests, rollout surge and daemon overhead before each migration batch. Ready
applications, PDBs and PVC bindings are acceptance gates, not a guarantee of
zero interruption for single-replica services.

## Rollback

Before any workload migration, revert this change through GitOps. The stable
pool should have no consumers. If probes or applications have already created
NodeClaims, inspect and move or remove those consumers first: deleting a
NodePool cascades deletion to its NodeClaims. Do not prune an occupied stable
pool as a configuration-only rollback.
