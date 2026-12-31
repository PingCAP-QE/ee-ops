# GitInsight broker HTTPS rollout

This is the deployment companion to the native HTTPS listener in
`PingCAP-QE/ee-apps` (`github-token-broker` and its Helm chart) and the verified
HTTPS client in `PingCAP-QE/gitinsight`.

The listener is **enabled on both clusters** (`apps/gcp/github-token-broker` and
`apps/tencentcloud/github-token-broker`). Both clusters publish Service HTTPS
port 443 through internal gateways that re-encrypt to the broker. The issuer accepts connections
only from the internal gateway Pods. ARC uses the same path as Jenkins.

For the retired public Google-JWT gateway route, see
[External access to the GitHub token broker](github-token-broker-external.md).

## What this TLS actually protects

The runner verifies the gateway certificate against its public root bundle.
BackendTLSPolicy verifies the native broker listener against the internal CA.
The GCP gateway exposes only POST `/v1/token`. Its fail-closed authzd check
requires `capability:github.token#invoke` before the broker evaluates the
caller's repository and permission limits.

GKE now enforces the policy with Calico. Verify the actual source and port
after changes using the [cluster rollout checks](#networkpolicy-enforcement).

It is server authentication only, not mutual TLS: callers prove identity with a
projected ServiceAccount token, which the broker validates with TokenReview plus
the caller policy. TLS adds confidentiality for credentials in flight; it does
not authorize anyone.

The public route that used to live at `prow.pingcap.net/gh-broker` is retired
(see [External access to the GitHub token broker](github-token-broker-external.md)):
it had no traffic and its client identity had no usable key.

In-cluster clients reach the broker through the `infra/eg-internal` Gateway on
`https://github-token-broker-gcp.pingcap.net`, the same shape as TencentCloud:
the Gateway terminates the agent's TLS with the public `*.pingcap.net` wildcard
and a `BackendTLSPolicy` re-encrypts to this same certificate, so the caller's SA
token and the minted App token never cross the pod network in clear text and no
CA has to be mounted into any agent image. `eg-internal` is a ClusterIP data
plane, so that name is reachable from pods only.

The remaining callers moved too: `ci-dashboard` (`apps` namespace) and `tibuild`
carry the gateway URL in their own configuration, `chatops-lark` reads it from its
Secret Manager config, and the GCP Tekton instance (`ee-cd`) receives it from its
trigger bindings (`gcp-*-build-params`), so no task or pipeline hardcodes an
endpoint. With that, the plaintext Service port is retired here as well: the app
still listens on `127.0.0.1:8080` for its own probes, but the Service publishes
`https:443` only and `networkPolicy.ingressNamespaces` is empty.

## GitInsight cutover

1. Before deploying, restrict the organization runner group `EE-GitInsight`
   to the private repository `PingCAP-QE/gitinsight` and only
   `PingCAP-QE/gitinsight/.github/workflows/daily-crawl.yml@refs/heads/main`.
   Verify the group enforces selected workflows and protect main. Stop if the
   restrictions cannot be enforced. A runner label alone is insufficient.
2. Pause scheduled and manual crawls, drain the shared runners and coordinate
   the GitInsight client change with the scale set rollout. The shared
   `arc-runner-set-pingcap-qe` also serves gitinsight-data, which needs no SA.
3. Apply the scale sets and broker policies. Confirm the old ARC ingress policy
   is pruned, both broker replicas are ready and the two runner sets use
   distinct chart-generated service accounts. Check the shared template
   has no token sources and the dedicated one projects a 600-second token.
   The broker and authzd both use the Kubernetes API audience.
   After trust-manager sync, check for a stale public CA ConfigMap in
   arc-runners and retire it once no old runners remain.

```bash
set -euo pipefail
: "${CONTEXT:?Set CONTEXT to the approved GCP kubeconfig context}"
kubectl --context "$CONTEXT" -n arc-runners get autoscalingrunnersets.actions.github.com \
  arc-runner-set-pingcap-qe arc-gitinsight \
  -o custom-columns=NAME:.metadata.name,SA:.spec.template.spec.serviceAccountName,AUTO:.spec.template.spec.automountServiceAccountToken
```

4. Move the external `github-token-broker-policy` rule from
   `arc-runners/arc-runner-set-pingcap-qe-gha-rs-no-permission` to
   `arc-runners/arc-gitinsight-gha-rs-no-permission`. Preserve approved crawl
   reads and restrict contents and pull request writes to
   `PingCAP-QE/gitinsight-data`. Confirm ESO sync and policy reload on both
   replicas. Grant only the dedicated caller `invoke` on
   `capability:github.token` in OpenFGA among ARC callers. Check the old
   caller is denied by both layers. These grants are managed outside GitOps. The five jobs share this
   identity, including its data publication grant.
5. Deploy the paired GitInsight workflow using `arc-gitinsight` and
   `https://github-token-broker-gcp.pingcap.net`. Verify the runner image
   provides Python 3 and `/etc/ssl/certs/ca-certificates.crt`. Confirm
   fresh direct connections to the broker Service fail from ARC, the gateway
   denies an ungranted identity, and GET /metrics is unrouted. Monitor one
   approved main crawl through the gateway before resuming schedules.
   Never print tokens or include them in command arguments.

On failure keep crawls paused, revoke the dedicated grant if necessary and
repair the group, client or policy before retrying. Keep the shared set
tokenless and the broker ingress restricted during rollback.

## Activated configuration

`apps/gcp/github-token-broker/release.yaml` and
`apps/tencentcloud/github-token-broker/release.yaml` pin their chart and
image versions independently. Both use the following TLS values.

```yaml
spec:
  values:
    server:
      tls:
        enabled: true
        port: 8443
        existingSecret: github-token-broker-tls
        certKey: tls.crt
        keyKey: tls.key
    service:
      httpsPort: 443
```

The chart maps these values to runtime `server.tls.enabled: true`,
`server.tls.address: ":8443"`,
`server.tls.cert_file: /etc/github-token-broker/tls/tls.crt` and
`server.tls.key_file: /etc/github-token-broker/tls/tls.key`. It mounts the existing
Secret read-only at `/etc/github-token-broker/tls` without `subPath`, so a renewed
pair is read on the next handshake without a restart, and it renders Service port
443 -> `targetPort: https`. The plaintext listener is retained inside the pod
for probes; the Service exposes only HTTPS. Gateway clients use the public
hostname and require no private CA mount.

`server.tls.port` must equal the allowed port in
`apps/gcp/github-token-broker/networkpolicy-gateway-https.yaml`; update both together
if changing it. The chart keeps the TLS port out of
`networkPolicy.ingressNamespaces` (chart `0.2.1`): that list admits the plaintext
consumers on 8080 only, `networkPolicy.tlsIngressNamespaces` is left empty, and
only eg-internal Pods in infra can connect to port 8443. `scripts/test_github_token_broker_https.py`
asserts the activated values, that `server.tls.existingSecret` is the Secret the
internal CA issues (`tls.yaml`), that no namespace gets the TLS port through the
chart's policy, and that the template above still matches the NetworkPolicy:

```bash
uv run --no-project --with pyyaml python3 -m unittest scripts/test_github_token_broker_https.py
```

## Certificate issuance (automated)

Issuance is owned by cert-manager, so no leaf certificate, private key or Secret
Manager object is provisioned by hand:

| Object | File | Purpose |
| :--- | :--- | :--- |
| `ClusterIssuer/internal-ca-selfsigned` | `infrastructure/gcp/cert-manager/post/cluster-issuers.yaml` | Bootstraps the CA certificate only |
| `Certificate/internal-ca` (namespace `cert-manager`) | `infrastructure/gcp/cert-manager/post/internal-ca.yaml` | The cluster-internal CA: 10-year duration, key never rotated implicitly |
| `ClusterIssuer/internal-ca` | `infrastructure/gcp/cert-manager/post/cluster-issuers.yaml` | Signs short-lived in-cluster service certificates |
| `Certificate/github-token-broker-tls` | `apps/gcp/github-token-broker/tls.yaml` | The broker leaf: 90-day duration, renews 30 days before expiry, re-keys on renewal |

Those objects are applied in two stages on purpose. The HelmReleases install
cert-manager's CRDs; the CA, issuers and Bundle are custom resources of those
CRDs. Flux server-side dry-runs a whole kustomization before applying anything, so
the two stages live in separate nested Kustomizations: `cert-manager-release`
(HelmReleases, with `healthChecks` so the stage is only Ready once the charts are)
and `cert-manager-post` (`dependsOn` the release stage). Putting them in one
kustomization deadlocks on `no matches for kind "Certificate" in version
"cert-manager.io/v1"` and also blocks every app that waits for `infrastructure`.

The leaf Secret name is fixed (`github-token-broker-tls`) because it is what the
chart mounts through `server.tls.existingSecret`. Renewal therefore needs no
operator step: cert-manager updates the Secret, kubelet swaps the projected volume
atomically, and the broker re-reads the pair on every handshake.

The earlier design pulled a prepared `github_token_broker_tls_json` object from
Secret Manager through the `ee-gcp-sm` store. That path is gone: nothing lives in
Secret Manager, so there is no certificate material to forget to provision, and a
missing remote object can no longer leave an ExternalSecret permanently unsynced.

Accepted trade-offs to review alongside the CA change:

- The CA private key lives in the `cert-manager` namespace alongside the add-on.
  It is not mounted into workloads, never enters Git, and is not readable from
  `arc-runners`.
- `ClusterIssuer/internal-ca` can sign any `Certificate` in the cluster, but every
  such certificate still lands through a reviewed GitOps change. Keep the issuer
  reserved for in-cluster service TLS.
- The trust anchor only reaches consumers that a reviewed `Bundle` targets.

Verify the issued Secret:

```bash
set -euo pipefail
: "${CONTEXT:?Set CONTEXT to the approved GCP kubeconfig context}"
kubectl --context "$CONTEXT" -n github-token-broker get certificate github-token-broker-tls \
  -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}{"\n"}'
kubectl --context "$CONTEXT" -n github-token-broker get secret github-token-broker-tls \
  -o jsonpath='{.type}{"\n"}'
```

The first command must print `True` and the second `kubernetes.io/tls`.

## TencentCloud cluster parity

`infrastructure/tencentcloud/cert-manager` installs the same cert-manager release
and the same cluster-internal CA, and
`apps/tencentcloud/github-token-broker/tls.yaml` issues the same leaf Secret name
from it. Both clusters expose the TLS listener on port 8443 via Service
port 443.

**Jenkins is the first HTTPS client there, and it needs no CA.** The listener is
published on the cluster's own internal gateway
(`github-token-broker-qcloud.pingcap.net`, `apps/tencentcloud/github-token-broker/httproute.yaml`),
which presents the public `*.pingcap.net` certificate and re-encrypts to the
pod's TLS listener through a `BackendTLSPolicy`; the agents therefore verify the
public certificate with the roots their images already ship, and no trust
material is mounted anywhere. `GIT_BROKER_URL` points at that name, and the
shared library passes no `--cacert` at all.

The gateway address is an internal CLB (`10.0.6.5`, RFC1918), so the endpoint is
reachable from the VPC and from nothing outside it — verified by timing out from
a corporate laptop against another route on the same gateway.

The plaintext Service port is gone: the 24h mint log had only `jenkins-tidb` and
`jenkins-tiflash` calling the broker, `ee-cd` has no Tekton any more and
`tibuild` minted nothing, so `networkPolicy.ingressNamespaces` is empty and the
rendered Service publishes `https:443` only. The app still listens on `:8080`
inside the pod for its own probes, which are container-port probes and need no
Service port.

The internal CA bundle is for the gateway's BackendTLSPolicy. The runner
uses the public CA bundle in its image. Test the gateway from the runner
network and verify certificate rotation on the backend separately.

## NetworkPolicy enforcement

The November 2026 observations of cross-namespace HTTP access predate the
loopback-only listener and the [GKE Calico rollout](gcp-network-policy-enablement.md).
Use new TCP connections to the HTTPS Service for negative tests. A refused
connection to the retired HTTP listener does not demonstrate isolation.

### TKE rollout order

1. Sync the broker HelmRelease and gateway policy first. The broker chart
   restricts egress and the separate policy admits only the internal Envoy
   Pods in `infra` on TCP 8443. Check the effective NetworkPolicies, not just
   the Helm values. Check the live Gateway Pod labels against the selector.
2. Verify DNS targets, the Kubernetes Service and its EndpointSlice and the
   private DNS result for `api.github.com` against the broker egress rules.
   Recheck these addresses whenever the cluster or SNI egress changes.
   TokenReview must reach the translated API port as well as the Service.
3. Install the managed `networkpolicy` add-on through the
   [TKE stack](https://github.com/PingCAP-QE/ee-infra/tree/main/terraform/tencentcloud/tidb-cicd)
   only after reviewing all namespaces. The add-on enables existing policies
   cluster-wide. Supernodes are outside its coverage. Keep the broker and
   untrusted jobs on regular nodes.
4. Require the controller DaemonSet to cover all eligible nodes. Check both
   broker replicas remain Ready. From `default`, confirm DNS and API access
   work but a fresh TCP connection to `github-token-broker.github-token-broker.svc:443`
   fails. Confirm the internal gateway can still reach the broker and
   observe normal authorized Jenkins traffic. Check Kafka, Redis and Flux
   health before declaring the rollout complete. Keep TokenReview and the
   caller allowlist enabled throughout.

## Rotation and rollback

Leaf rotation is automatic: cert-manager renews 30 days before expiry, re-keys the
pair, the Secret change propagates through the projected volume, and the server
reloads the certificate/key pair on each new TLS handshake. No pod restart is
required for a valid pair, and no operator step is needed at renewal time.

For an approved early or emergency re-issue:

```bash
set -euo pipefail
: "${CONTEXT:?Set CONTEXT to the approved GCP kubeconfig context}"
cmctl renew --namespace github-token-broker github-token-broker-tls --context "$CONTEXT"
```

Then verify the Secret update and every replica's new handshake rather than
assuming the command itself completes rotation. A healthy old HTTP probe alone
does not demonstrate HTTPS readiness.

Rotating the **CA** is a different, coordinated change. Its key is not rotated
implicitly (`rotationPolicy: Never`), so a CA change means re-keying: distribute
an overlapping bundle that carries both the old and the new CA certificate,
re-issue every leaf, confirm all consumers, and only then retire the old root.
Update the `Bundle` source and the affected `Certificate` resources in the same
reviewed change. Do not add an insecure verifier bypass.

TLS activation is **broker-wide**: missing/malformed/mismatched certificate/key
material or a failed HTTPS bind prevents the process from serving either
listener. A bad activation can therefore interrupt every existing HTTP consumer
and probe, not just GitInsight. So:

- Watch the broker for **5 minutes** after Flux reconciles: every replica `Ready`,
  `/healthz` 200 on both listeners, no restart loop, one fresh handshake per
  replica, and one request from each existing HTTP consumer path that shares this
  broker.
- Keep the pre-activation revision of
  `apps/gcp/github-token-broker/release.yaml` (`server.tls.enabled: false`, no
  `service.httpsPort`) as the rollback target. Revert the activation change and let
  Flux reconcile; the chart then renders without the HTTPS listener, Service 443
  and the TLS mount, exactly as before.
- Do not roll back by deleting `Certificate/github-token-broker-tls` or its Secret:
  they are inert while the listener is disabled and are needed for the retry.

If activation fails, pause the affected crawl. An operator must revert the
activation GitOps change to the reviewed pre-activation HelmRelease and verify
broker recovery; do not try to hide the failure by weakening TLS or changing
broker authorization. Correct and re-review the TLS/trust problem before
retrying. Do not downgrade the HTTPS client to plaintext or mark the finding
fixed. Successful additive activation preserves the existing HTTP interface;
those consumers' later migration is a separate scope.
