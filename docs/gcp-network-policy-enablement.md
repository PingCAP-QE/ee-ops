# GCP NetworkPolicy operations and rollout record

GKE enforces NetworkPolicy through Calico on
`pingcap-testing-account/us-central1-c/prow`. Flux pruned the last of the nine
temporary policies on 2026-12-19 at 07:56:15 UTC. The network rollout and its
GitOps cleanup are complete. Coverage still depends on the Pod selectors and
policy directions in each namespace.

## Scope and evidence

The 2026-12-16 preflight found 22 NetworkPolicies across the nine migration
namespaces, a disabled add-on and no Calico or anetd DaemonSet.
[Preparation #3142](https://github.com/PingCAP-QE/ee-ops/pull/3142) staged
permanent repairs and the temporary policies.
[Manual approval #3143](https://github.com/PingCAP-QE/ee-ops/pull/3143)
preceded the [GKE configuration change](https://github.com/PingCAP-QE/ee-infra/pull/237)
and [approval of the specific plan #3163](https://github.com/PingCAP-QE/ee-ops/pull/3163).

The original joint review used the following revisions.

- ee-infra at `ce496a9d45378a1075e3545ea8017f817a8b201d`
- ee-ops at `20f49166e5530af3f34e2cbe9d9b9a030dd259c1`, refreshed onto
  `b52d836dc2886667c2ae2e8e7a8ae88ae8778600` for this preparation
- ci at `f4267ad3c19a8be2546af126ba15ac886baabf48`

Read-only follow-up confirmed the live Prow plugin configuration targets
`http://el-github.ee-cd.svc:8080`, EventListener Pods carry `eventlistener`
labels, and TaskRun Pods carry `tekton.dev/task` labels. Labels select network
peers. Keep webhook HMAC and application authentication in place.

## Permanent rule repairs

| Source | Destination | Permit | Kept outside the exception |
| --- | --- | --- | --- |
| prow Pods | ee-cd, `eventlistener=github` | TCP 8080 egress | Other listeners, build Pods, other namespaces/ports |
| ee-cd, Task `pingcap-deliver-images` | ee-cd, `eventlistener=notify` | TCP 8080 ingress | Same label in another namespace, other TaskRun Pods |
| ee-cd, Task `pingcap-deliver-binaries` | ee-cd, `eventlistener=harbor` | TCP 8080 ingress | Other TaskRun Pods and other listener ports |
| tekton-pipelines controller | cs, cloudevents-server | TCP 80 ingress | TaskRun Pods and other controllers |
| Prow CSE collector and tikv/pd unit test shards 1–3 | cs, cloudevents-server | TCP 80 ingress | Other Prow jobs and other namespaces |
| Internal Envoy gateway in infra | Prow tichi-web | TCP 3000 [#3186](https://github.com/PingCAP-QE/ee-ops/pull/3186) | Other infra callers and other Pod targets |
| infra | dl-approval | TCP 8080 on the Pod behind Service port 80 [#3185](https://github.com/PingCAP-QE/ee-ops/pull/3185) | Health port 8081 |
| Native GKE global LB proxies | dl-public | TCP 80 from `35.191.0.0/16`, `130.211.0.0/22` | dl-management, arbitrary client CIDRs, other ports |
| Native GKE IPv4 health probers | dl-public | TCP 8001 from `35.191.0.0/16` only | `130.211.0.0/22`, namespace-wide infra access, other ports |

The callback targets are defaults in ci's `tekton/v1/tasks/delivery/` Tasks,
used by `tekton/v1/pipelines/pingcap-build-package-linux.yaml` without overriding
the callback URLs. Dedicated callback policies retain ee-cd's default-deny
for build Pods and do not open every EventListener to all TaskRuns.

The two delivery listeners accept only the corresponding Task. Kyverno
reserves their labels for controller-created `tibuild-publisher` Pods and
prevents assigning the labels by patching another Pod. The GitHub and
TiBuild listeners still verify HMAC.

CloudEvents accepts unsigned HTTP from the native Tekton controller and the
four reporting jobs. The Prow controller assigns the job labels at creation
(including Tide batches for PD). Both NetworkPolicies and admission must
remain enabled. This limits who can connect. It cannot attest individual
payloads from a permitted job, including code under test, or isolate a
compromised node. Keep the service internal. Before reactivating GKE Jenkins
or adding a producer, verify its Pod identity and update the allowlist and
negative tests. Check fresh connections and successful ingestion after sync.

`dl-public` attaches to `infra/external-https`, whose live GatewayClass is
`gke-l7-global-external-managed`. Traffic reaches the backend directly.
Its HealthCheckPolicy probes TCP 8001 `/livez`. The existing infra allowance on
port 80 is preserved. Port 8001 admits only the Google IPv4 health-check range.
The management policy is unchanged. Recheck these ranges if the GatewayClass
or load balancer topology changes. See
[GKE Gateway firewall sources](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/firewall-rules#gateway).

The GA offline-package Task downloads directly from Google Artifact Registry
with ORAS ([ci#5772](https://github.com/PingCAP-QE/ci/pull/5772)). The legacy
`dl` app accepts TCP 80 only from the Envoy Pods of `infra/eg-internal`,
where OIDC protects `/dl`. The `dl-management` and `dl-public` delivery policies
remain separate. Restore the Task's ingress exception before rolling back
to a release Task that reads from `dl.dl.svc`.

## Address selection and Flux variables

### Google LB sources

Google uses two public CIDRs for proxy and health-check traffic.
The `dl-delivery` Kustomization in `apps/gcp/dl/flux.yaml` defines
`GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR` and `GKE_GLOBAL_LB_ADDITIONAL_PROXY_IPV4_CIDR` in
`spec.postBuild.substitute`. Port 80 uses both variables. Port 8001 uses only
`GKE_GLOBAL_LB_HEALTH_CHECK_IPV4_CIDR` (`35.191.0.0/16`). This matches the current
[GFE backend IPv4 health-check source definition](https://docs.cloud.google.com/load-balancing/docs/health-check-concepts#ip-ranges),
which differs from the pair of GFE request source ranges. Read-only rechecks
confirmed `external-https` uses `gke-l7-global-external-managed` and the live
HealthCheckPolicy uses HTTP on 8001 `/livez`. Do not apply this split unchanged
to a different LB class or address family.
There are no fallback copies of these values in the policy.

Both values are inline Flux variables owned by the same Kustomization.
An edit to this map is reconciled with that Kustomization. Flux does **not**
discover Google ranges automatically. The ee-ops maintainers must review the
[Google source range documentation](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/firewall-rules#gateway)
when the LB topology changes. Update the map in a PR if necessary and verify
both data and health-check paths after reconciliation.

Keep substitution on `dl-delivery`. Enabling it on the parent `apps` Kustomization
would affect unrelated application variables. Raw `kustomize build`
leaves placeholders. The offline tests exercise the actual Flux post-build
substitution, including changed values and failure on an undefined variable.

### DNS endpoint selection

Read-only checks on 2026-12-16 confirmed the following settings.

- `kube-system/kube-dns` Service selector is `k8s-app=kube-dns`, with TCP/UDP 53.
- Its EndpointSlices reference ordinary kube-system Pods, which carry that label
  and have `hostNetwork: false`. DNS backend IPs were `10.112.4.39` and
  `10.112.38.188` at the time of the check. Policy selection follows Pod labels.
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
an explicit destination exception. Test fresh TCP/UDP DNS queries from selected
callers through the Service before and after each change.

### Updating exact API addresses

Read-only verification on 2026-12-16 found `default/kubernetes` at
`10.116.0.1:443`, with **no Service selector**. Its EndpointSlice points to
`10.128.0.37:443` without a Pod targetRef. GKE reports that same address as the
private control-plane endpoint. The API server is managed outside the workload
Pod set. A `kube-system` namespace/Pod selector cannot represent it. Standard
NetworkPolicy also has no Service-name or EndpointSlice-reference peer type.

Keep exact `/32` exceptions for the Service and managed endpoint to cover the
Service/DNAT paths, limited to TCP 443. The broker's former `10.116.0.0/20`
Service CIDR exception is now `10.116.0.1/32`. Other Services on 443 need
their own rules. Public GitHub CIDRs and other rules retain their scope.
Do not replace the API rule with an empty Pod/namespace selector or the entire
node/Service subnet.

The ee-ops maintainers should run these **read-only** checks before approving
a control-plane or Service address change and after a cluster recreation or
network migration.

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
   The stored values require manual updates when the addresses change.
2. If addresses differ, update both consumers in one reviewed PR, rerun the
   traffic contracts, and record the fresh evidence. Multiple ready endpoints
   require one exact host rule each. Review address-family changes separately.
   An IPv6 endpoint needs its own `/128` rule.
3. For a planned transition, add the confirmed new address while retaining the
   old address, reconcile before the change where possible, and verify API
   requests from both consumers using new connections. Remove the old exception
   only after it is no longer served and verification passes. If an endpoint
   already changed, treat this as policy drift and restore access through the
   reviewed recovery path before proceeding with rollout.
4. Update the API address fixtures in the offline tests together with the rule
   values. Compare the fixtures against the live cluster separately.

## Rollout and runtime evidence

Flux removed the temporary `netpol-enablement-compat` policies one namespace
per PR. Each selected all Pods and allowed both directions. Kubernetes combines
matching allow rules, so the temporary policies kept both directions open.
Each removal was followed by fresh same-node and cross-node connections
from both permitted and unrelated callers.

| Batch | Namespace | Preflight policies | Removal | Evidence from 2026-12-19 UTC |
| ---: | --- | ---: | --- | --- |
| 1 | tibuild | 1 | [#3182](https://github.com/PingCAP-QE/ee-ops/pull/3182) | Four allowed namespaces reached both API Pods and the Service. Unrelated connections timed out. |
| 2 | dl-approval | 1 | [#3188](https://github.com/PingCAP-QE/ee-ops/pull/3188) | Gateway path, management API, DNS and database connectivity passed. The health listener stayed private. |
| 2 | ee-authz | 5 | [#3191](https://github.com/PingCAP-QE/ee-ops/pull/3191) | The gateway reached authzd. The check proxy reached OpenFGA. Probes confirmed direct access restrictions and both metrics targets were up. |
| 3 | github-token-broker | 4 | [#3193](https://github.com/PingCAP-QE/ee-ops/pull/3193) | ARC namespace probes verified the CA and six readiness responses. Both broker paths reached DNS, the Kubernetes API, GitHub and onboarding. |
| 4 | ee-cd | 2 | [#3194](https://github.com/PingCAP-QE/ee-ops/pull/3194) | Signed TiBuild and GitHub events produced successful runs. Task-labelled probes reached their intended listeners. Ordinary build probes could reach neither callback. |
| 4 | prow | 2 | [#3196](https://github.com/PingCAP-QE/ee-ops/pull/3196) | The GitHub listener remained reachable and Notify was blocked. Tichi, hook, deck, owners, ghproxy, DNS, API, GCS and Jenkins checks passed. |
| 5 | dl | 2 | [#3198](https://github.com/PingCAP-QE/ee-ops/pull/3198) | The backend remained `HEALTHY`. Invalid links reached the delivery handler. Management and legacy OCI list, HEAD and checksum GET passed. |
| 6 | kafka | 2 | [#3200](https://github.com/PingCAP-QE/ee-ops/pull/3200) | Two client namespaces verified bootstrap and all three broker certificates. Ordinary callers timed out on 9090, 9091 and 8443. Strimzi reconciled the cluster. |
| 6 | flux-system | 3 | [#3201](https://github.com/PingCAP-QE/ee-ops/pull/3201) | Controller traffic, webhooks and metrics remained available. Unrelated callers could no longer reach private controller endpoints. |

The six-node check included application and whitelist nodes. On each node Prow
could reach `el-github` and could not reach `el-notify`. TiBuild control probes
reached both. Recheck the live node set after autoscaling.

The signed PD DevBuild `bp-pd-release-linux-arm64-m6qgj` completed all seven
TaskRuns after the ee-cd change. Three Harbor callbacks returned distinct event
IDs. Dev images matched no delivery rules and the publisher URL was empty,
so the pipeline skipped publication and image notification. A separate probe
with the delivery Task label tested the Notify connection. After the Prow
change, the GitHub listener triggered `coderabbit-review-label-92pbh`.
The TaskRun succeeded.
Four Kubernetes presubmits completed and we checked two nonempty GCS build logs.

### Limits of the live checks

We used real workloads and read-only probes. No release, new share grant,
offline-package upload or ARC token request was generated for validation.
The public route returned the application's expected rejection and security
headers. We did not observe a valid grant download or independently attribute
live downloads to both GFE CIDRs. The rendered policy tests cover the two
source ranges and the narrower health exception. Verify those paths on the
next authorized delivery, along with any expected release-only follow-up trigger.

## GitOps cleanup

Flux reconciled `39d84b6e` with an empty inventory for
`flux-system/network-policy-enablement`. At that point there were no
`netpol-enablement-compat` policies. The parent still owned that empty
Kustomization. [Cleanup #3202](https://github.com/PingCAP-QE/ee-ops/pull/3202)
removed the child, its directory and the parent entry together. The parent
render lost only the empty owner. All 77 other objects were identical.
The 15 permanent policy tests remain in CD Test. All 69 Python tests in
`scripts/tests` and the application and infrastructure manifest validators passed.

At 08:12:09 UTC the infrastructure controller deleted the empty owner.
After reconciliation at `f13b4715` the cluster had zero compatibility policies.
All 26 remaining NetworkPolicy UIDs and specifications matched the pre-cleanup
snapshot. Fresh probes across the nine namespaces and the Flux-specific checks
on two nodes gave 54 expected connections and 34 expected timeouts. All probes
were removed. All 19 Flux Kustomizations, 26 HelmReleases and 86 ExternalSecrets
were Ready. Both Terraform stacks reported `NoDrift`.

The post-cleanup inventory found policies in ten namespaces, including
`ee-portal` outside the nine batches. The TiBuild API selector excludes the
worker Pods. The legacy dl Service uses separate Pods. Flux still allows egress
by design. The pre-existing `github-token-broker/egress-test` selected no
running Pods during the check.

## Rechecking enforcement and recovering from a failure

Check the managed add-on and the live node set before interpreting probe results.
Match a Ready Calico Pod to every Ready node and check the DaemonSet counts
again after node additions and removals. The cluster autoscaler can change
the set during a check.

```bash
context=gke_pingcap-testing-account_us-central1-c_prow
gcloud container clusters describe prow --project=pingcap-testing-account \
  --location=us-central1-c --format='yaml(status,networkPolicy,addonsConfig.networkPolicyConfig)'
kubectl --context="$context" get nodes -L projectcalico.org/ds-ready
kubectl --context="$context" -n kube-system get daemonset calico-node
kubectl --context="$context" -n kube-system get pods -l k8s-app=calico-node -o wide
kubectl --context="$context" get networkpolicies -A
kubectl --context="$context" -n flux-system get kustomizations
```

Use fresh connections on the same node and across nodes. Confirm that a denied
destination is reachable from an allowed source. An HTTP 401 or 403 means the
request reached an application authentication check. Preserve HMAC validation,
workload identity and normal application authorization.

When investigating a change, match the workload and its expected downstream
effects to the actual trigger filters.

- Follow a Prow webhook to the GitHub listener and expected TaskRun. Check
  presubmit completion and uploaded logs.
- Follow a signed TiBuild event through build, publication and any matching
  Harbor or Notify callback. Verify the expected downstream trigger separately.
- Check dl-public backend health and both proxy ranges on port 80. Only the
  approved health range should reach port 8001. Check the management approval
  boundary and the legacy packaging client's list, download and upload paths.
- Recheck the broker and ARC, DNS over TCP and UDP, API access, Workload
  Identity where used, Kafka clients, Flux, Tofu and External Secrets.
- Confirm that unrelated TaskRun Pods and namespaces cannot initiate the
  restricted paths.

### Recovery

Stop on a reproducible legitimate traffic failure. Check selectors, destination
ports after Service translation, and both ingress and egress. Correct the
specific rule through GitOps and recheck new connections. Reverting #3202
alone would restore an empty owner and leave traffic unchanged.

If emergency compatibility is required, use the affected removal PR's parent
to recover only that namespace's manifest. Restore the dedicated owner, its
parent entry and a valid Kustomize path containing only that manifest in a
reviewed PR. Confirm the inventory and remove the temporary allowance once the
permanent rule is repaired. Restoring all nine would widen unrelated access.
Keep administrator API access available if GitOps itself is impaired and
reconcile the reviewed source of truth after recovery.

Compatibility rules cannot fix CNI or node failures. Disabling enforcement
also recreates nodes. Before any future enforcement change, review the
controller's plan under manual approval, reject cluster or node-pool
replacement and unrelated changes, and arrange a staffed window with surge
capacity and drained jobs. Include Prow, Tekton, ARC, Jenkins and macOS
builds. Some jobs run for hours and publishing may be non-idempotent.

## Offline regression checks

Run `python3 scripts/tests/test_gcp_network_policy.py` from the repository root
with Kustomize, yq v4 and Flux v2.8.x available. CD Test pins Flux v2.8.1.
The suite renders the affected Kustomizations with real Flux substitution
for `dl-delivery`. It checks traffic peers, ports, CIDRs, DNS Pod changes,
API host exceptions, callback boundaries and Flux controller access. CD Test
runs it in the apps job. Check manifests with the standard validator in both
`apps/` and `infrastructure/`. Runtime probes are still needed to verify
CNI enforcement and Service translation.
