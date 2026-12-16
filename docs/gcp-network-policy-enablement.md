# GCP NetworkPolicy enablement preparation

Status: preparation only, 2026-12-16. This change does not enable GKE
NetworkPolicy, change Terraform approval, reconcile a cluster, or update nodes.
The compatibility resources are wired into GitOps and would be applied after a
future merge and reconciliation; the draft PR itself does not deploy them.

## Scope and evidence

Target: `pingcap-testing-account/us-central1-c/prow`.
The read-only preflight found 22 NetworkPolicies across the nine namespaces below,
`addonsConfig.networkPolicyConfig.disabled=true`, and no managed Calico/anetd
DaemonSet. Recheck the live inventory and enforcement state before merging or
starting enablement: an allow-all policy also widens access if enforcement has
since been enabled. Existing objects and successful requests do not prove isolation.

The joint review used these upstream revisions:

- ee-infra: `ce496a9d45378a1075e3545ea8017f817a8b201d`
- ee-ops: `20f49166e5530af3f34e2cbe9d9b9a030dd259c1`, refreshed onto
  `b52d836dc2886667c2ae2e8e7a8ae88ae8778600` for this preparation
- ci: `f4267ad3c19a8be2546af126ba15ac886baabf48`

Read-only follow-up confirmed the live Prow plugin configuration targets
`http://el-github.ee-cd.svc:8080`, EventListener Pods carry `eventlistener`
labels, and TaskRun Pods carry `tekton.dev/task` labels. Labels express network
selection, not caller authentication; preserve webhook HMAC and application auth.

## Permanent rule repairs

| Source | Destination | Permit | Kept outside the exception |
| --- | --- | --- | --- |
| prow Pods | ee-cd, `eventlistener=github` | TCP 8080 egress | Other listeners, build Pods, other namespaces/ports |
| ee-cd, Task `pingcap-deliver-images` | ee-cd, `eventlistener=notify` | TCP 8080 ingress | Same label in another namespace, other TaskRun Pods |
| ee-cd, Task `pingcap-deliver-binaries` | ee-cd, `eventlistener=harbor` | TCP 8080 ingress | Other TaskRun Pods and other listener ports |
| Native GKE global LB / health checks | dl-public | TCP 80 and 8001 from `35.191.0.0/16`, `130.211.0.0/22` | dl-management, arbitrary client CIDRs, other ports |

The callback targets are defaults in ci's `tekton/v1/tasks/delivery/` Tasks,
used by `tekton/v1/pipelines/pingcap-build-package-linux.yaml` without overriding
the callback URLs. Dedicated callback policies retain ee-cd's default-deny
for build Pods and do not open every EventListener to all TaskRuns.

`dl-public` attaches to `infra/external-https`, whose live GatewayClass is
`gke-l7-global-external-managed`; it does not traverse Envoy Pods in `infra`.
Its HealthCheckPolicy probes TCP 8001 `/livez`. The existing infra allowance is
preserved, and the Google source ranges are added only to dl-public. Recheck
these ranges if the GatewayClass/load-balancer topology changes. See
[GKE Gateway firewall sources](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/firewall-rules#gateway).

The GA offline-package Task uses the separate `dl.dl.svc` legacy Service.
Its selector differs from dl-management/dl-public; this change neither expands
management access to ee-cd nor applies the delivery policies to that legacy app.

## Temporary compatibility layer

`infrastructure/gcp/network-policy-enablement.yaml` creates a dedicated Flux
Kustomization in `flux-system`. It owns only the nine `netpol-enablement-compat`
policies under `infrastructure/gcp/network-policy-enablement/`. There is no
namespace transformer or targetNamespace; it does not create namespaces.

| Namespace | Existing policies at preflight | Removal batch |
| --- | ---: | ---: |
| tibuild | 1 | 1 |
| dl-approval | 1 | 2 |
| ee-authz | 5 | 2 |
| github-token-broker | 4 | 3 |
| ee-cd | 2 | 4 |
| prow | 2 | 4 |
| dl | 2 | 5 |
| kafka | 2 | 6 |
| flux-system | 3 | 6 |

Each temporary policy selects every Pod and allows all ingress and egress in its
namespace. Kubernetes unions allows, so this deliberately bypasses the existing
restrictions during the later node rollout. **It is not audit mode and does not
provide isolation.** The permanent repairs above become testable as restrictions
only after the corresponding compatibility policy is removed.

Owner: the ee-ops maintainers under repository OWNERS. Tracking and removal gates
are annotated on each resource. There is no automatic expiry: deleting a policy
on a timer could break CI before its dependency matrix is verified. Track removal
through per-batch follow-up PRs; do not leave the allow-all policies indefinitely.
Namespaces without policies are outside this layer, not implicitly hardened.

## Later rollout prerequisites (separate changes)

1. Review this preparation PR and confirm current namespace inventory, Pod labels,
   actual LB/NEG source traffic, DNS/API/identity dependencies and workload health.
2. Independently put the GCP Terraform CR into manual plan approval and verify
   that it has taken effect before merging an ee-infra enablement change.
   This preparation leaves `approvePlan: auto` unchanged.
3. Confirm all compatibility policies are reconciled and Ready before approving
   any enforcement plan. Review the plan against the controller's real state;
   reject cluster/node-pool replacement or unrelated settings changes.
4. Arrange a staffed node-recreation window, surge/quota capacity and task drain:
   Prow, ee-cd, Jenkins per-repository/default agents, ARC and mac build chains.
   Retries do not guarantee resumable workspaces or idempotent publishing;
   Jenkins jobs include 90/120-minute limits and Darwin templates allow 6 hours.

No cluster enablement/apply operation is part of this PR.

## Removal, acceptance and recovery

Remove one namespace's YAML file and its resource entry in a reviewed PR; the
Flux Kustomization has `prune: true`, so that policy will be deleted. Removing
only the file without the entry makes the build fail. Do not remove the entire
Flux Kustomization to start staged rollout: that could prune all nine bypasses
at once. Remove its parent entry/resource only after all batches finish.

For each batch, use fresh connections from both allowed and denied sources,
on the same node and across nodes. Preserve application authentication checks;
HTTP 401/403 is not a NetworkPolicy denial. Verify:

- Prow webhook -> GitHub listener -> expected TaskRun, plus presubmit/log upload.
- Signed TiBuild event -> pipeline -> publish -> notify/harbor callback -> expected
  follow-up trigger. Listener HTTP 202 alone does not prove the callback worked.
- dl-public backend health on 8001, share download on 80, management approval
  boundary, and legacy offline-package list/download/upload.
- Token broker/ARC, DNS, API, Workload Identity where actually used, Kafka clients,
  and Flux/tofu/external-secrets after rescheduling.
- Unrelated TaskRun Pods and namespaces cannot initiate the restricted paths.

Stop the batch on a reproducible legitimate traffic failure. Restore the affected
namespace's compatibility file and resource entry through GitOps, then recheck new
connections. Keep administrator API access and a reviewed copy of these manifests
available for emergency recovery if GitOps is impaired; reconcile the source of
truth before Flux can prune emergency recovery resources. Restoring compatibility
only addresses policy mistakes, not CNI/node failures. Do not toggle enforcement
as a fast recovery: disabling it also recreates nodes.

Offline rendering/schema checks do not exercise the dataplane. No runtime
acceptance is claimed while enforcement is disabled or compatibility remains.

## Final cleanup gate

Owner: the ee-ops maintainers. Final cleanup is a required follow-up PR after
all six removal batches pass runtime acceptance. The migration is not complete
until the following checklist is closed:

- [ ] Remove all nine compatibility policies through the staged removal PRs;
  confirm no `netpol-enablement-compat` objects remain and the dedicated Flux
  Kustomization has reconciled the empty resource inventory. Keep its build path
  valid with `resources: []` until the final cleanup PR removes the owner.
- [ ] Delete `infrastructure/gcp/network-policy-enablement/` in full, including
  its now-empty `kustomization.yaml`.
- [ ] Delete `infrastructure/gcp/network-policy-enablement.yaml` and remove its
  entry from `infrastructure/gcp/kustomization.yaml` in the same cleanup PR.
- [ ] Update the offline tests to stop rendering the removed compatibility path
  and remove its migration-only assertions. Retain the permanent traffic-contract
  tests and their CD Test invocation; rerun them and manifest validation.
- [ ] After that PR reconciles, confirm the Flux Kustomization is gone, no
  compatibility policies remain, and infrastructure/application reconciliation
  and the permanent network boundaries still pass acceptance.
- [ ] Record the cleanup PR and verification evidence here and mark the
  migration complete. Keep this runbook and the permanent rule repairs.

Do not delete the directory or its Flux owner while any batch still needs its
compatibility policy. The final cleanup gate has no automatic expiry.

## Offline regression checks

Run `python3 scripts/tests/test_gcp_network_policy.py` from the repository root.
It renders the affected Kustomizations and checks allowed/denied peers, ports,
CIDRs, callback namespace boundaries and single-namespace bypass removal. The
CD Test apps leg also runs it. Its small TCP/selector model does not simulate
CNI enforcement or Service NAT. Run the standard manifest validator in both
`apps/` and `infrastructure/` for YAML, Kustomize and schema validation.
