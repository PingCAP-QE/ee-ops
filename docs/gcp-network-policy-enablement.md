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
| Native GKE global LB proxies | dl-public | TCP 80 from `35.191.0.0/16`, `130.211.0.0/22` | dl-management, arbitrary client CIDRs, other ports |
| Native GKE IPv4 health probers | dl-public | TCP 8001 from `35.191.0.0/16` only | `130.211.0.0/22`, namespace-wide infra access, other ports |

The callback targets are defaults in ci's `tekton/v1/tasks/delivery/` Tasks,
used by `tekton/v1/pipelines/pingcap-build-package-linux.yaml` without overriding
the callback URLs. Dedicated callback policies retain ee-cd's default-deny
for build Pods and do not open every EventListener to all TaskRuns.

`dl-public` attaches to `infra/external-https`, whose live GatewayClass is
`gke-l7-global-external-managed`; it does not traverse Envoy Pods in `infra`.
Its HealthCheckPolicy probes TCP 8001 `/livez`. The existing infra allowance on
port 80 is preserved; port 8001 admits only the Google IPv4 health-check range,
with no namespace-wide infra allowance. Management policy is unchanged. Recheck
these ranges if the GatewayClass/load-balancer topology changes. See
[GKE Gateway firewall sources](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/firewall-rules#gateway).

The GA offline-package Task uses the separate `dl.dl.svc` legacy Service.
Its selector differs from dl-management/dl-public; this change neither expands
management access to ee-cd nor applies the delivery policies to that legacy app.

## Address selection and Flux variables

### Google LB sources

The two public LB CIDRs remain Google proxy/health-check sources, not cluster
Service addresses. `apps/gcp/dl/flux.yaml`, in the `dl-delivery` Kustomization,
defines `GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR` and `GKE_GLOBAL_LB_ADDITIONAL_PROXY_IPV4_CIDR` in
`spec.postBuild.substitute`. Port 80 uses both variables; port 8001 uses only
`GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR` (`35.191.0.0/16`). This matches the current
[GFE backend IPv4 health-check source definition](https://docs.cloud.google.com/load-balancing/docs/health-check-concepts#ip-ranges),
which differs from the pair of GFE request source ranges. Read-only rechecks
confirmed `external-https` uses `gke-l7-global-external-managed` and the live
HealthCheckPolicy uses HTTP on 8001 `/livez`. Do not apply this split unchanged
to a different LB class or address family.
There are no fallback copies of these values in the policy.

This uses inline Flux variables rather than an extra ConfigMap: two values have
one permanent owning Kustomization and can be reviewed in the same Git change.
An edit to this map is reconciled with that Kustomization. Flux does **not**
discover Google ranges automatically. The ee-ops maintainers must review the
[Google source range documentation](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/firewall-rules#gateway)
when the LB class/topology changes and before enforcement, update this map in a
PR if necessary, and verify both data and health-check paths after reconciliation.

Do not enable substitution on the parent `apps` Kustomization just to resolve
these variables: it renders unrelated nested Kustomizations with their own
application variables. Keep the map on `dl-delivery`. Raw `kustomize build`
leaves placeholders; the offline tests exercise the actual Flux post-build
substitution, including changed values and failure on an undefined variable.

### DNS: selector replaces the fixed Service IP

Read-only verification on 2026-12-16 found:

- `kube-system/kube-dns` Service selector is `k8s-app=kube-dns`, with TCP/UDP 53.
- Its EndpointSlices reference ordinary kube-system Pods, which carry that label
  and have `hostNetwork: false`. DNS backend IPs were `10.112.4.39` and
  `10.112.38.188`; these are observations, not policy inputs.
- The cluster has no enabled NodeLocal DNSCache and no node-local-dns DaemonSet.
- A running Prow ghproxy Pod's `/etc/resolv.conf` points to the kube-dns Service
  `10.116.0.10`.

Prow and dl-approval no longer keep a DNS Service `/32`. Their DNS egress, plus
the broker's existing DNS egress, uses **one peer** combining namespace
`kube-system` and Pod label `k8s-app=kube-dns`, on TCP/UDP 53. This selects the
backends after Service DNAT and excludes other kube-system Pods. Backend Pod IP
churn requires no Git edits.

Before changing DNS provider, enabling NodeLocal DNSCache/Cloud DNS, changing
DNS labels or moving to hostNetwork DNS, rerun the checks below and review the
policy in the same planned change. A host-network/link-local DNS path may need
an explicit destination exception; do not add a speculative IP fallback now.
Enforcement is still off, so Service-to-backend behavior must pass fresh TCP/UDP
DNS probes under the chosen Calico dataplane before each bypass is removed.

### API: exact IPs remain necessary, with a coordinated update procedure

Read-only verification on 2026-12-16 found `default/kubernetes` at
`10.116.0.1:443`, with **no Service selector**. Its EndpointSlice points to
`10.128.0.37:443` without a Pod targetRef. GKE reports that same address as the
private control-plane endpoint. The API server is managed outside the workload
Pod set; a `kube-system` namespace/Pod selector cannot represent it. Standard
NetworkPolicy also has no Service-name or EndpointSlice-reference peer type.

Keep exact `/32` exceptions for the Service and managed endpoint to cover the
Service/DNAT paths, limited to TCP 443. The broker's former `10.116.0.0/20`
Service-CIDR exception is narrowed to `10.116.0.1/32`; other Services on 443 are
not implicitly admitted. Public GitHub CIDRs and other rules retain their scope.
Do not replace the API rule with an empty Pod/namespace selector or the entire
node/Service subnet.

Owner: the ee-ops maintainers. Before enabling enforcement, before approving a
control-plane endpoint/Service address change, and after a cluster recreation
or networking migration, run these **read-only** checks:

```bash
context=gke_pingcap-testing-account_us-central1-c_prow
kubectl --context="$context" -n default get service kubernetes -o yaml
kubectl --context="$context" -n default get endpointslices \
  -l kubernetes.io/service-name=kubernetes -o yaml
kubectl --context="$context" -n kube-system get service kube-dns -o yaml
kubectl --context="$context" -n kube-system get endpointslices \
  -l kubernetes.io/service-name=kube-dns -o yaml
kubectl --context="$context" -n kube-system get pods \
  -l k8s-app=kube-dns -o wide
kubectl --context="$context" -n kube-system get daemonsets
# Also read /etc/resolv.conf in a representative existing caller Pod.
gcloud container clusters describe prow --project=pingcap-testing-account \
  --location=us-central1-c \
  --format='json(privateClusterConfig,controlPlaneEndpointsConfig,dnsConfig,addonsConfig.dnsCacheConfig)'
```

1. Compare the Service IP and **all ready IPv4 API EndpointSlice addresses** with
   the API exceptions in both `apps/gcp/prow/post/netpol-egress.yaml` and
   `apps/gcp/github-token-broker/release.yaml` (`values.networkPolicy.egress`).
   The stored values are a reviewed snapshot, not live endpoint discovery.
2. If addresses differ, update both consumers in one reviewed PR, rerun the
   traffic contracts, and record the fresh evidence. Multiple ready endpoints
   require one exact host rule each. Review address-family changes separately;
   an IPv6 endpoint needs `/128`, not a copied IPv4 rule.
3. For a planned transition, add the confirmed new address while retaining the
   old address, reconcile before the change where possible, and verify API
   requests from both consumers using new connections. Remove the old exception
   only after it is no longer served and verification passes. If an endpoint
   already changed, treat this as policy drift and restore access through the
   reviewed recovery path before proceeding with rollout.
4. Update the API address fixtures in the offline tests together with the rule
   values; test success alone cannot establish that fixtures match the cluster.
   There is no endpoint-watching controller/automatic Git update in this PR.

The DNS checks above also gate removal of every namespace compatibility policy
that selects a DNS caller. Keep the permanent rule/update notes when cleaning up
the temporary `network-policy-enablement` directory.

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
- dl-public backend health from `35.191.0.0/16` on 8001; reject
  `130.211.0.0/22` and infra Pod access to 8001 after bypass removal. Verify
  share download through both GFE proxy ranges on 80, management approval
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

Run `python3 scripts/tests/test_gcp_network_policy.py` from the repository root
with kustomize, yq v4 and Flux v2.8.x available (CD Test pins Flux v2.8.1).
It renders the affected Kustomizations, including real Flux substitution for
`dl-delivery`, and checks allowed/denied peers, ports, CIDRs, DNS Pod-IP churn,
API host exceptions, callback boundaries and single-namespace bypass removal. The
CD Test apps leg also runs it. Its small TCP/selector model does not simulate
CNI enforcement or Service NAT. Run the standard manifest validator in both
`apps/` and `infrastructure/` for YAML, Kustomize and schema validation.
