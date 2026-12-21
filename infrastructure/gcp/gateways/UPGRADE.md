# GKE Envoy Gateway upgrade rehearsal

Scope is the GCP Envoy release. Do not apply upstream install.yaml. GKE owns
the Gateway API CRDs and serves a subset of the Standard channel. Flux owns
eight gateway.envoyproxy.io CRDs separately from the Helm release. A missing
resource in the release Kustomization can be pruned.

## Preflight

Run from the repository root with kubectl matching the target Kubernetes
minor, yq v4, kustomize, helm, jq and Python 3. Review the current production
context before collecting status. Keep snapshots private. Do not collect
Secrets, full xDS dumps, OAuth query strings, identity headers or cookies.

```bash
set -euo pipefail
kubectl config current-context
kubectl version
kubectl -n infra get kustomizations.kustomize.toolkit.fluxcd.io envoy-gateway-release gateway-config
kubectl -n infra get helmrelease envoy-gateway
kubectl -n infra get deploy,pdb,hpa
kubectl -n infra get gateway eg-internal -o json | jq '.status | {conditions,listeners}'
kubectl -n infra get svc eg-internal -o json | jq '.spec.ports'
kubectl -n infra get endpointslice -l kubernetes.io/service-name=eg-internal
kubectl get httproute -A -o json | jq -r '.items[] | [.metadata.namespace,.metadata.name,([.spec.parentRefs[].name]|join(",")),(.spec.rules|length)] | @tsv'
kubectl get securitypolicies.gateway.envoyproxy.io,backendtrafficpolicies.gateway.envoyproxy.io,httproutefilters.gateway.envoyproxy.io,envoyproxies.gateway.envoyproxy.io -A
kubectl get backendtlspolicies,referencegrants -A
kubectl get crd -o json | jq -r '.items[] | select(.spec.group=="gateway.envoyproxy.io" or .spec.group=="gateway.networking.k8s.io") | [.metadata.name,([.spec.versions[]|select(.served)|.name]|join(",")),(.status.storedVersions|join(","))] | @tsv'
```

Check the active parent by namespace, name, section and controller. Require
current observedGeneration and positive Accepted and ResolvedRefs. Historical
parents may remain after migration. Check Programmed, actual deployment images
and healthy NEG endpoints separately. Record Flux source SHA, Helm artifact
digest, release generation and working rollback commit. First verify the
inventory still matches the reviewed 14 routes (46 rules), eight security
policies, one EnvoyProxy, one HTTPRouteFilter and one BackendTrafficPolicy.
Reassess any drift before changing versions.

Record the last 24 hours and seven comparable daily windows of request count,
5xx, backend p95, authentication failures, authorization denies, webhook errors
and active streams. Track backend replacements separately. Mark missing
telemetry as unavailable. Agree thresholds and recovery owner before rollout.

## Verify both releases

```bash
work=$(mktemp -d)
for v in v1.9.3 v1.10.1
do
  curl -fsSL --retry 3 "https://github.com/envoyproxy/gateway/releases/download/$v/envoy-gateway-crds.yaml" -o "$work/$v-crds.yaml"
  helm pull oci://docker.io/envoyproxy/gateway-helm --version "$v" --destination "$work"
done
python3 scripts/check_gcp_envoy_upgrade.py --base origin/main --artifacts "$work"
python3 scripts/check_gcp_gateway_tls.py
python3 -m unittest discover -s scripts/tests -p test_gcp_gateway_tls.py
python3 -m unittest discover -s scripts/tests -p test_gcp_envoy_upgrade.py
bash scripts/check_ee_portal_routes.sh
python3 -m unittest discover -s scripts/tests -p test_ee_portal_routes.py
bash scripts/check_gcp_route_csrf.sh
bash scripts/check_authz_security.sh
bash scripts/check_authz_registry_pin.sh
```

The guard compares the PR base and candidate on pull requests. A standalone
run without `--base` checks the current configuration only. The optional
artifact check verifies the downloaded bytes. Compare the OCI manifest
digests below with Helm's output separately. The chart archive digest is the
OCI chart layer digest. Verify the original repository and image access
from the target network before rollout.

| Chart | OCI manifest SHA-256 | Expected Envoy |
| --- | --- | --- |
| v1.9.3 | `be1b8f163a338f94e7d6532336c08d6856fc70a0b790ac14a2826a54d23e0dd3` | distroless-v1.39.5 |
| v1.10.1 | `5f9c690878489c3560d841a73a9d1228ed6616bbb4e40844aee9a853e0fdee9a` | distroless-v1.40.2 |

Render both versions with the checked-in values and the candidate flag below.
Verify no additional CRDs, unexpected privilege, chart source, Service or
webhook changes. Check the rendered controller ConfigMap, certgen and
shutdown-manager images. Re-render the actual candidate PR without overrides.

```bash
base=infrastructure/gcp/gateways/envoy-gateway
yq eval '.spec.values' "$base/release-envoy-gateway.yaml" > "$work/values.yaml"
yq eval 'del(.config.envoyGateway.runtimeFlags.disabled)' "$work/values.yaml" > "$work/old.yaml"
helm template envoy-gateway "$work/gateway-helm-v1.9.3.tgz" -n infra -f "$work/old.yaml" --kube-version 1.37.1 > "$work/old-render.yaml"
helm template envoy-gateway "$work/gateway-helm-v1.10.1.tgz" -n infra -f "$work/values.yaml" --kube-version 1.37.1 --set 'config.envoyGateway.runtimeFlags.disabled[0]=OIDCTokenCookieChunking' > "$work/new-render.yaml"
diff -u "$work/old-render.yaml" "$work/new-render.yaml" || test "$?" -eq 1
```

## Isolation and rehearsal

Use a dedicated disposable cluster, kubeconfig and test identities. Never
install a second controller against the production GatewayClass. For local
testing install only the six Standard types served by GKE (GatewayClass,
Gateway, HTTPRoute, BackendTLSPolicy, ReferenceGrant and TLSRoute). A local
pass cannot establish managed GKE admission, NEG health or certificate
delivery. Schedule those checks separately.

1. Establish the old release and proxy baseline. Use fresh TLS material, a
   dedicated OAuth client, an isolated identity provider for failure tests
   and a harmless backend. Disable access logging of authentication traffic.
   Exercise both listeners, HTTP/1.1, HTTP/2 and a wrong SAN. Assert missing
   JWT providers and denied identities never reach the protected service.
2. Add a second proxy before upgrading. Verify readiness and independent
   endpoint health. Keep old endpoints serving until new NEGs are healthy.
   Retain Service identity, HTTPS appProtocol on 8443,
   clustering, probe path and filter ordering. Check PDB and surge capacity.
3. Apply only the new Envoy CRDs in the lab. Check all eight Established.
   Replay sanitized objects using strict server dry-run and check the old
   controller still reconciles. A CRD dry-run alone cannot test new fields.
4. Upgrade the controller with `OIDCTokenCookieChunking` disabled and no
   login policy edits. Observe old/new proxy overlap, xDS, TLS, interrupted
   callbacks, refresh, long requests, oversized cookies and drain. Keep
   `EnvoyProxyPatch` enabled for the Service patch. Test both browser and
   machine paths including authorization dependency failure.
5. Rehearse rollback to the old controller with expanded CRDs, then upgrade
   again. In isolation only, separately test two policies sharing a fresh
   cookie suffix. Replace the entire cookieNames object. Verify the second
   route no longer redirects, denied users still fail, logout clears both
   sessions and nonmembers keep their own sessions. Rehearse withdrawal
   using fresh independent names and verify old identities cannot reappear.
   After withdrawal, remove new fields and repeat the downgrade. Confirm
   signing out as A and signing in as B in another tab cannot restore A
   or replay writes on rollback.
   Do not enable shared login in this production upgrade.
6. Record per-stage timings, HTTP failures and recovery, not credentials.
   Delete disposable test credentials and the temporary cluster. Preserve
   evidence for review and explicitly identify untested conditions.

## Production boundaries and rollback

| Stage | Envoy CRDs | Chart | Change |
| --- | --- | --- | --- |
| Baseline and capacity | v1.9.3 | v1.9.3 | Verify two healthy proxies before proceeding |
| CRDs only | v1.10.1 | v1.9.3 | Change only the release asset URL |
| Controller and proxies | v1.10.1 | v1.10.1 | Pin the chart and disable token chunking |

Use one PR per stage in either direction. The CI guard rejects diagonal
jumps. Keep both Helm CRD operations at Skip and values.crds.enabled false.
Confirm the expected Flux revision and actual Helm, controller and proxy
readiness at each step. Do not treat Kustomization dependencies as a Helm
readiness signal. Observe capacity and CRD changes for at least 30 minutes
each and the final upgrade for 24 hours including peak traffic.

Stop on any authorization regression, stale identity, lost healthy endpoints,
persistent xDS rejection or unexplained error spike. Disable unsafe writes
first. Withdraw new session fields before controller rollback and prove old
cookie names are safe to reuse. Revert the controller PR through GitOps,
including the new runtime flag. Retain expanded CRDs and working capacity.
Revert CRDs separately only after verifying stored versions, old-schema
compatibility and a tested recovery. Never delete and recreate CRDs or
force field ownership. Keep the chunking guard until rollback to 1.39 is
retired. Review the session guard separately before introducing a suffix.

## Prow application cookie boundary

Portal and TiBuild share OIDC cookies using the same host-only suffix.
Keep the two hostnames independent. The gateway must consume credentials
before business traffic loses its Cookie header. On every new Prow rule,
remove Cookie on the upstream request and Set-Cookie on the upstream
response with HTTPRoute header modifiers. Merge removals with any existing
identity header checks. Preserve OAuth callbacks, refresh and logout.
For gRPC external authorization, explicitly allow only the needed headers
in headersToExtAuth. The check runs before the router strips cookies.

Only the Deck rule (prow/prow rule 0) and approval grants rule
(dl-approval/dl-approval-grants rule 0) are trusted to receive matching
host cookies and set cookies on the host. Keep these applications in
the same trust boundary as the gateway. Do not log cookies. Reassess
the exception on ownership or backend changes. Hook, Owners and TiChi
must not inherit the Deck exception. Keep Dashboard login independent.
Direct GKE routes and same-origin scripts are outside this control.

The Portal, TiBuild and Approval conflict routes return 400 for duplicate ee-apps-v1 session
fields before OAuth can choose a value. They have no application backend.
Keep route methods, paths and suffix synchronized. Only remove the
duplicate fields on the affected host. Never clear all site cookies.

For rollout, verify every rendered route and both TiBuild authorization
policies before removing the extension and its filter ordering. Wait
for deletion, fresh accepted route status, healthy endpoints and both
proxies to stop executing Lua before disabling the controller feature.
Keep the admission guard in place. Test both login directions, logout,
refresh, Deck login, approval CSRF and machine JWT independently.

If a route fails, keep native filters on unaffected routes. To restore
the old boundary, first restore the restricted admission exception and
controller support from the previous revisions, verify the controller,
then restore the extension and ordering together. Verify both proxies
before reverting native removals. For an identity mix-up, withdraw
sharing using fresh distinct suffixes and retain application filtering.
