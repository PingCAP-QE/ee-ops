# Authenticated TLS from GKE to Envoy

The public GKE Gateway previously terminated TLS and forwarded both Prow hosts
to `infra/eg-internal:80`. Cookies, machine Bearer tokens and request bodies
therefore crossed that hop in plaintext. The final configuration uses:

```text
client --HTTPS--> GKE --authenticated HTTPS:8443--> Envoy --HTTP--> application
```

This change covers the GKE-to-Envoy hop. Application Deployments, Services,
HTTPRoutes and OIDC/JWT policies are unchanged. Envoy's existing public-CA
listener on 443 remains available to internal GitHub token broker callers.

## Certificate and routing

- cert-manager issues `infra/eg-internal-backend-tls` from `ClusterIssuer/internal-ca`.
  It renews automatically, 30 days before the 90-day certificate expires; Envoy
  consumes the Secret through SDS.
- trust-manager publishes only the CA certificate to
  `infra/eg-internal-backend-ca`. Its write scope adds only `infra`.
- `cert-manager-post` waits for Certificate Ready and Bundle Synced at the
  current generation. `gateway-config` depends on that readiness.
- Envoy's dedicated 8443 listener has no hostname constraint, so probes without
  SNI work and both public Host headers can select their existing HTTPRoutes.
  GKE verifies the private backend DNS SAN `eg-internal.infra.svc` using
  BackendTLSPolicy; the HTTP Host header remains unchanged.
- The EnvoyProxy Service patch sets `appProtocol: HTTPS`. The policy targets
  Service port `https-8443`; a TLS port number alone does not enable HTTPS.
- `/eg-healthz` returns a static 200 on the GKE backend listener. Both the GKE
  request hop and its serving-port health check use HTTPS. The 3600-second
  artifact download timeout is unchanged.
- There is no HTTP listener in the final configuration. `allowedRoutes` governs
  route attachment, not which pods can connect; it is not network isolation.

## Caller audit (2026-12-14)

No direct client references to `eg-internal` or its current ClusterIP were found
in ee-ops, the local PingCAP-QE/ci checkout, or the GCP cluster's 417 Pods,
560 workload objects, 457 ConfigMaps and 253 Secrets. Secret values were checked
in memory; only matching object/key names would be reported. The only backend
reference was the public GKE forwarding route. All 13 application/health routes
attached to this Gateway had no listener section or port constraint.

This is a configuration audit, not a packet capture: endpoints constructed at
runtime or external callers are not ruled out. Before retirement, confirm the
plaintext listener has no remaining traffic after GKE has moved to 8443.

The separate committed-log part of the Helix finding was addressed by #3008
(`60b695e7`), which removed `zot.log` and ignored `*.log`. That deletion does not
purge older Git history.

## Staged GitOps rollout

The fix is split into preparation, cutover and HTTP-retirement commits. Promote
them as **separate GitOps revisions** with the gates below. Merging/squashing the
whole draft at once does not give Flux a gate between commits. First land the
preparation commit in a separate PR, then the cutover commit, then the final
retirement change. This draft collects the complete fix for review; do not merge
the final tree directly into a cluster still using port 80.

1. **Prepare:** install the certificate/CA delivery, Flux readiness dependencies,
   HTTPS listener and port-scoped BackendTLSPolicy, retaining the existing HTTP
   route, health check and listener. Wait for `cert-manager-release` and
   `cert-manager-post` Ready, Certificate Ready, Bundle Synced and the new Gateway
   listener Accepted/Programmed. Confirm the generated Service port is named
   `https-8443`, has `appProtocol: HTTPS` and retains its Envoy-generated targetPort.
2. **Cut over:** change the GKE backend reference to 8443, switch the health check
   to HTTPS and bind the health route to the new listener. Keep port 80 until the
   new NEG is healthy and all application checks pass. BackendTLSPolicy may have
   no GKE ancestor until this step references its Service port.
3. **Retire HTTP:** after confirming no remaining HTTP traffic, remove the port
   80 listener. Verify the generated Service and Envoy listeners no longer expose
   it. Existing application routes attach to HTTPS without changes.

Schedule the cutover in a maintenance window: HealthCheckPolicy is Service-scoped,
so switching its protocol can make the old port-80 backend unhealthy while GKE
provisions the new 8443 NEG/backend. Retaining the listener alone does not guarantee
an uninterrupted load-balancer transition. Monitor backend health and public error
rates throughout that step.

Local checks, from the repository root:

```bash
python3 scripts/check_gcp_gateway_tls.py
kustomize build infrastructure/gcp/gateways/config
kustomize build infrastructure/gcp/cert-manager/post
kustomize build infrastructure/gcp/cert-manager/release
kustomize build infrastructure/gcp/gateways
kustomize build infrastructure/gcp/cert-manager
git diff --check
```

Use `--context gke_pingcap-testing-account_us-central1-c_prow` for every kubectl
command. Before applying a stage, run its rendered manifests through
`kubectl apply --server-side --dry-run=server --field-manager=kustomize-controller`.
Dry-run validates admission/schema only; it does not establish the connections
or prove the GKE controller accepted its TLS policy.

## Runtime acceptance gates

During preparation, port-forward `svc/eg-internal` from `infra` to local port
18443 (remote port 8443). Save only `ConfigMap/eg-internal-backend-ca`'s `ca.crt`
to a temporary file. Confirm a verified handshake both with and without SNI:

```bash
openssl s_client -connect 127.0.0.1:18443 \
  -servername eg-internal.infra.svc -verify_hostname eg-internal.infra.svc \
  -verify_return_error -CAfile /tmp/eg-internal-backend-ca.crt </dev/null
printf 'GET /eg-healthz HTTP/1.1\r\nHost: healthcheck\r\nConnection: close\r\n\r\n' | \
  openssl s_client -connect 127.0.0.1:18443 -noservername \
  -verify_hostname eg-internal.infra.svc -verify_return_error \
  -CAfile /tmp/eg-internal-backend-ca.crt -quiet
```

The second command must return 200. No real session cookie or Bearer token is
needed for these probes. A wrong hostname or unrelated CA must fail verification.

After cutover:

- BackendTLSPolicy must report Accepted and ResolvedRefs True for the **GKE
  `external-https` ancestor**, at the current generation. The Envoy controller
  serving the same cluster is not evidence that GKE applied the policy.
- GKE's generated global backend service must use HTTPS with backend certificate
  validation configured, and its 8443 NEG endpoints must be healthy. Inspect it
  with `gcloud compute backend-services describe` and `get-health` in project
  `pingcap-testing-account`; do not treat a healthy probe alone as TLS validation.
- For both Prow hostnames, check public Deck and webhook routing, OIDC callback
  and login for tibuild/Dashboard/Tekton/dl-approval, and a permitted machine JWT
  operation. Missing/invalid machine credentials must still be denied. Exercise
  existing authenticated clients without putting tokens in command arguments or
  logs. Check the internal broker's existing 443 path too.
- Watch error rates and remaining traffic on port 80 before retirement. After
  retirement, a direct connection to Service port 80 must fail.

If cutover fails, retain the working HTTP listener while diagnosing the new
backend. Any rollback of GKE routing to HTTP restores the original exposure;
record it as an incomplete fix. After HTTP retirement, prepare and validate a
replacement before changing the serving path again.

Only after these runtime gates pass, submit “我已修好，等待重新检查” in
[Helix](https://helix.pingcap.net/me/github/code-security/findings/2c84ee16-f101-465a-bd0d-c46f7fac9909)
with the rollout and #3008 evidence.

References: [GKE backend TLS](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/secure-gateway#configure_backend_tls),
[GKE health policies](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/configure-gateway-resources),
[EnvoyProxy Service patches](https://gateway.envoyproxy.io/v1.9/tasks/operations/customize-envoyproxy/).
