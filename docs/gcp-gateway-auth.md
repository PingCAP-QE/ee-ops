# GCP Gateway authentication and authorization model

This document defines where authentication and authorization live for services
exposed through the GCP Envoy Gateway. It is the reference for new HTTPRoutes
and for security findings that ask for "authentication" on an internal service.

## Scope

Applies to `apps/gcp/**` and `infrastructure/gcp/**`. The TencentCloud and prod2
clusters follow the same pattern, but their route inventory is maintained
separately.

## Principles

1. **Authentication is a Gateway concern.** Validate Google OIDC sessions for
   browser traffic and Google ID tokens (JWT) for machine traffic in
   `SecurityPolicy`. Do not add OIDC/JWT validation middleware to each service.
   Dashboard retains independent Google and API-key verification in its backend;
   see the finite same-URL routing exception below.
2. **Authorization is layered.** The Gateway enforces route-level principal
   allowlists; the unified authorization service (`authzd` + OpenFGA,
   `apps/gcp/authzd`) decides what a browser or machine caller may do on a given path and
   capability; and the service enforces object-level ownership, tenant
   isolation and business roles that neither of the other two can see.
   Removing one layer must not leave the next one failing open.
3. **Separate credential modes, never mixed.** A browser route is OIDC-only. A
   machine route is JWT-only and selected by an `Authorization: Bearer ...`
   header match, except the narrow Dashboard backend-API-key routes
   described below. Their Header match selects routing, not identity. Do not put
   optional JWT or `passThroughAuthHeader` on a browser route: a non-canonical
   Authorization header must not skip OIDC.
4. **Identity comes from the Gateway.** A service may trust `X-User-*` only if
   the Gateway stripped client-supplied values and injected verified claims.
   Until that normalizer exists, a service must not treat request headers as an
   authenticated identity.
5. **Public routes are explicit.** A route is public only when listed in
   "Public allowlist" below. Every other public HTTPRoute needs a
   `SecurityPolicy`, or an explicitly reviewed backend-authenticated exception.
   The prepared Dashboard Key routes below are backend-authenticated exceptions,
   not public allowlist entries or proof of production activation.
6. **A protected Service is not reachable directly.** Gateway policy only
   decides what happens to traffic that arrives *through* the Gateway. When the
   service cannot authenticate callers itself, a `NetworkPolicy` must restrict
   its ingress to the Gateway and to the consumers named with a reason —
   otherwise any Pod in the cluster can skip every `SecurityPolicy` with a
   ClusterIP request. `tibuild`'s API is the reference implementation
   (`apps/gcp/tibuild/v2/networkpolicy.yaml`). The GKE cluster currently runs
   with `networkPolicyConfig.disabled: true` (see
   `docs/github-token-broker-https.md`), so these policies are committed but do
   not filter traffic yet: until enforcement is switched on, the service's own
   authorization is what refuses a direct ClusterIP caller, and it has to fail
   closed on its own.

## Current inventory (GCP)

Dashboard's last verified live inventory is Phase B, with Key routes absent.
This PR's desired Phase C exceptions are explicitly marked **prepared** below;
source registration is not evidence of production activation.

| Route | Auth | Notes |
| --- | --- | --- |
| `prow.tidb.net/` and `prow.pingcap.net/` (`prow` HTTPRoute) | Public allowlist | Prow Deck UI; upstream parity |
| `prow.pingcap.net/hook` | Public + Prow HMAC | GitHub webhook |
| `prow.pingcap.net/ti-community-owners`, `/tichi` | Public allowlist | Prow plugins |
| `prow.pingcap.net/web` | Shared Google OIDC, JWT and Workspace claim | Static GET and HEAD only. See [Portal operations](ee-portal-operations.md). |
| `prow.pingcap.net/dl/grants` | Shared Google OIDC and verified service identity | API and session endpoints. The service checks CSRF, ownership and approval rights. |
| `prow.pingcap.net/gsa/api/v1/upstreams` | Shared Google OIDC and `authzd` | Per-upstream advisory fork reads for builds. |
| `prow.pingcap.net/github-broker/api/v1` | Shared Google OIDC, CSRF and `authzd` | GCP pilot reads and non-issuing simulation. |
| `prow.pingcap.net/gsa-broker/api/v1` | Shared Google OIDC, JWT, Workspace and service authorization | GET only. Dedicated TLS port 9443. A verified pilot can read one pinned upstream. No credential issuance. |
| `prow.pingcap.net/tibuild` (browser) | OIDC + CSRF + `authzd` | All four build scenarios enforce `tibuild_scenario:<scenario>#access` on list, detail, create and rerun. Dev uses verified Workspace team membership. GSA, Hotfix and Refresh use verified email grants. |
| `prow.pingcap.net/tibuild` (`Authorization: Bearer`) | JWT + allowlist, then `authzd` | `tibuild-v2-machine-jwt`; service accounts only, then scenario access for builds and per-path checks for other APIs in OpenFGA (`apps/gcp/authzd/registry/`). `extAuth` fails closed (`failOpen: false`, 503 on error); a path the registry does not list is denied |
| `tibuild/api` in-cluster (`v2-tibuild-v2.tibuild.svc`) | NetworkPolicy + service authz | Only selected workloads in `tibuild`, `chatops-lark` and `ee-cd` can reach 80. API calls require TokenReview and a per-account `allow_routes` entry. Only `eg-internal` Envoy pods can reach 8081. |
| `prow.pingcap.net/dashboard/` | OIDC + CSRF + Workspace GET/HEAD | Independent backend ID-token validation |
| `prow.pingcap.net/dashboard/api/v1/...` (17 Exact GETs with Key Header) | Backend API-key verification | `ci-dashboard-key-read` + `ci-dashboard-key-pages`; same existing URLs |
| `prow.pingcap.net/tekton` | OIDC + CSRF + Workspace GET/HEAD | Read-only Tekton Dashboard |
| `prow.pingcap.net/dl` | OIDC + CSRF + Workspace GET/HEAD | Internal downloads with backend target allowlist |
| `prow.pingcap.net/jenkins` | Public allowlist | Community read-only Jenkins |
| `cla.pingcap.net/` | Public app auth | CLA signature flow |
| `prow.tidb.net/*` catch-all | Public allowlist | GKE → Envoy forwarder; host/path routing only |
| `*/eg-healthz` | Internal | Envoy health check |

No public HTTPRoute exists for `publisher` (removed),
`cloudevents-server`, `mac-builder-operator` log API or `vector_search`. Those
services are ClusterIP-only; Gateway policy does not apply. If one is exposed
later, add a route and a policy in the same change.

The static EE Portal serves only `GET` and `HEAD` on
`prow.pingcap.net/web`. The `apps/ee-portal-oidc` SecurityPolicy requires
Google login. A mandatory JWT check validates the forwarded ID token for the
EE Apps OAuth client. An explicit deny-by-default rule requires the exact
Google Workspace claim `hd=pingcap.com`. The gateway removes credentials
before sending requests to Nginx. The browser still calls `/tibuild` directly
under the independent TiBuild policy. No Portal workload can access the API
through a new NetworkPolicy grant.

`authzd` itself is internal: it is reached only over gRPC from the `eg-internal`
data plane (`apps/gcp/authzd/network.yaml`) and has no HTTP route.

## Workspace read access

For internal downloads and both dashboards, OIDC login supplies a Google ID
token. The Gateway validates the signature, issuer and shared OAuth client
audience, then requires the signed `hd` claim to equal `pingcap.com` and
the method to be GET or HEAD. All other requests default to Deny. Keep
the prefix matches so writes cannot fall through to another backend.
Neither the Authorization header nor a client-supplied email selects a user.

The dl and Tekton routes remove the ID token before proxying. CI Dashboard
still receives and validates its signed token and checks restricted pages.
The more specific `/dl/grants` route retains its own approval and ownership
checks. API keys and internal service calls keep their separate policies.

### OAuth client rotation and verification

1. Inventory the shared client by searching for its current client ID and
   `google-oauth2-client-ee-apps`. Register every existing callback on the
   replacement client before switching. Include the CI Dashboard, Tekton and
   download callbacks under `/dashboard`, `/tekton` and `/dl`.
2. Coordinate the Secret Manager update with the JWT audiences, authzd
   credentials and their CI checks. Keep the previous client available for
   rollback. During reconciliation a mismatched audience will deny reads.
3. Confirm the ExternalSecrets are synced, each policy is Accepted and the
   Dashboard backend has reloaded its client ID. Sign in again and check
   a download, a Tekton log and both Dashboard browser routes.

In an isolated Gateway test, supply a signed test token at the OIDC output.
Expect a missing, expired or malformed token to fail JWT validation. A valid
token without the required hosted domain or a POST or PUT must be denied.
If valid sessions fail, check issuer keys, audience and policy status. Restore
the previous client and matching audiences together if needed. Keep JWT
validation mandatory throughout.

## Public allowlist

These are intentionally reachable without Gateway authentication:

- Prow Deck `/`, `/hook`, `/ti-community-owners`, `/tichi` (open-source CI).
- `/config`, `/prowjobs.js`, `/tide-history.js` (upstream Prow parity; accepted
  risk, no credential values).
- `/jenkins` (community read-only).
- `cla.pingcap.net` signature flow.
- `eg-healthz`.

Everything else needs OIDC or JWT, or a separately reviewed backend-authenticated
exception. The two Dashboard Key routes are such narrow exceptions, not
additions to this public allowlist.

## Dashboard exception: same-URL backend-authenticated reads

**Phase C rollout history.** Phase A
[#3070](https://github.com/PingCAP-QE/ee-ops/pull/3070) and app-only Phase B
[#3079](https://github.com/PingCAP-QE/ee-ops/pull/3079) are merged and deployed.
Dashboard 1.10.5 (`v2026.12.6-27-g5872ba76`) already independently authenticates
Keys. Its unique required `CI_DASHBOARD_API_CLIENTS_JSON` reference remains exactly
`ci-dashboard-api-clients/clients.json`, without literal or `optional`. No job,
worker, other field, envFrom or ConfigMap/prefix consumer is permitted. This change
adds no business API, URL prefix, image, credential, OAuth client or app restart.

`ci-dashboard-key-read` and `ci-dashboard-key-pages` use only `prow.pingcap.net`,
parent `infra/eg-internal`, and the existing **17 Exact GET URLs** under
`/dashboard/api/v1/...`. Two HTTPRoute objects (8+9) only fit the 16-rule limit.
Each requires Header `X-CI-Dashboard-API-Key` with RegularExpression `.*`, then
rewrites to the corresponding existing `/api/v1/...` on `ci-dashboard:80`, preserving
queries. The [runbook](credential-rotation/dashboard-api-key.md) lists all 17 paths;
no wildcard, prefix fallback, filters/freshness/status/cost/utilization, UI or write
permission is implied. The rejected `/dashboard-api/` prefix is not used. Endpoint
access is not repo/team row isolation.

Header matching selects routing, **not authentication**. Missing Header retains
Google; present invalid/empty/whitespace/repeated Key values reach backend denial,
never Google fallback. Do not change `.*` to `.+`: empty headers must not fall
through. Exact path and GET/Header specificity win over both the old browser prefix
and the three old Exact GET matches, independent of creation order. A valid Key
uses existing backend hash, expiry and exact permission verification, including
direct Service/Pod access; it does not manufacture employee identity.

Only those two new routes have `authz.pingcap.net/exempt`, documenting backend
independent per-client authentication and exact GET authorization, not anonymous
access. They must inherit no SecurityPolicy/BackendTrafficPolicy: no gateway Key
store, Google OIDC/CSRF, `passThroughAuthHeader` or retry attachment. Existing
browser OIDC/CSRF targets, signed ID-token forwarding in
`X-CI-Dashboard-ID-Token`, separate OIDC session-token encryption, alias host and
Utilization email authorization remain unchanged. Session encryption does not
establish encryption of that upstream request header. Other paths/methods retain their
original browser policies even with this Header; no public denial code is promised
outside the 17 approved GET matches. API config errors fail closed for Key requests
without changing Google traffic/shared readiness; readiness is not auth proof.

Operator Phase B checks passed 17 real-Key reads on each new app Pod and negative,
cache and direct-Service controls. Both domains passed current authenticated
trend/Utilization, invalid-Key no-fallback and session-reload checks; token-expiry
refresh remains untested. A separate fake-client two-path isolated probe on the
installed Gateway 1.9.3 / Envoy 1.39.5 passed 19/19 HTTP cases, including Header
ambiguities, query forwarding and the old Exact-route tie. Its runner's cleanup
failure remains recorded; later explicit reads verified cleanup and unchanged
production specs. Astra audited the artifacts, not live cluster requests. This is
not all-17 production ingress, real OAuth, error-cache or capacity acceptance.

The runbook records owner/expiry, private config equality verification, accepted
inherited Secret readers and the dedicated raw-Secret reader (no VM binding/JSON
key). It also records the deferred 500/504/Cloud NAT availability risk, which this
change neither fixes nor treats as resolved. Preparation does not authorize merge
or activation of the actual PR. Before activation, reverify serving replicas,
config and known-risk authorization. After authorized activation, verify all 17
outer-ingress mappings and real-Key/cache/denial/browser behavior before delivery. Flux/Helm/Envoy are not
atomic; use the runbook's both-routes-first rollback and full-replica revocation.
Current source/effective guards strictly require this contract; no phase flags or
disabled checks. The low-frequency caller agreement is not a server-enforced limiter.

## Gaps that are not Gateway-only

- **`b8720cf0` privileged operations.** Done at the Gateway:
  `tibuild-v2` publish/hotfix/artifact/tidbcloud paths use the JWT-only policy
  (`privileged-access.yaml`). That policy calls `authzd` for the per-path
  capability check. Browser writes cover build creation and [scenario reruns](gcp-route-csrf.md#scenario-reruns).
  `chatops-lark` sender authorization and the token broker's fail-open policy
  are service-side checks and cannot be expressed by an HTTP SecurityPolicy.
- **`615a8b6d` client-supplied identity.** `tibuild-v2` read `X-User-*` without
  the Gateway setting or stripping them. All three layers now close it: the
  machine path uses JWT, where `claimToHeaders` writes the claims Envoy
  verified; the API is no longer reachable from other namespaces
  (`networkpolicy.yaml`); and the browser route removes the client's
  `X-User-Id`/`X-User-Email`/`X-User-Name` before forwarding
  (`release.yaml`, guarded by `scripts/check_gcp_route_csrf.sh`). The service
  additionally refuses to treat those headers as a principal
  (`identity.Policy.TrustHeaders` defaults to false). Object-level ownership
  checks stay in the service (`PingCAP-QE/ee-apps` `tibuild/pkg/authz` and the
  build-ownership rule) so a caller behind the Gateway still cannot touch
  another user's build.
- **`ci-dashboard` row-level authorization.** The Gateway verifies the user, but
  which repositories/jobs/spend rows a user may see is application
  authorization.
- **`tibuild` in-service authorization.** On the isolated Gateway listener,
  TiBuild verifies the credential and preserves per-build ownership checks.
  authzd enforces the operation grants. Setting `-gateway-build-addr`
  also restricts the main listener to verified Kubernetes service accounts
  with matching route grants for reads and writes. See the
  [listener and grant migration](gcp-route-csrf.md).
- **`dl` KS3/OCI/GCS target scope.** The Gateway can require authentication, but
  bucket/registry allowlists remain in `dl` (and are already enforced for OCI
  and GCS).

## Identity normalizer

Envoy Gateway OIDC can forward the ID token (`forwardIDToken.header`) but cannot
map claims to `X-User-*` headers. Recommended design:

1. Add an `ext_proc` identity normalizer in front of the protected routes.
2. It strips every inbound `X-User-*` header.
3. It validates the forwarded ID token (or consumes the verified JWT claims)
   and injects `X-User-Id`, `X-User-Email`, `X-User-Name` from verified claims.
4. Services keep only the existing `identity.Middleware` and never trust
   headers that did not come from the normalizer.

Alternative: standardize on a single `X-User-Id-Token` header and a shared
library that validates it in each service. This still puts token handling in
service code and is therefore the fallback, not the preferred design.

## Phased rollout

1. **Done:** browser `/tibuild` is OIDC-only; machine route is JWT-only;
   publisher/tibuild-v1 findings are closed as removed code.
2. **Done:** the EE Portal route (`prow.tidb.net/ee`, including its
   `/ee/api/tibuild` proxy to the whole TiBuild API) is removed from this repo —
   it authorized any OIDC employee with no principal allowlist. The static `/web` route requires the exact
   Google Workspace claim `hd=pingcap.com` and has no API proxy.
   [Service policies](ee-portal-operations.md) control business access.
3. Browser builds share the OIDC session and CSRF policy. Bearer requests
   use the JWT policy. Both use authzd to enforce a scenario grant on every
   build operation. Other privileged APIs still require the machine route.
4. The Gateway forwards all authorized TiBuild API calls to port 8081.
   TiBuild verifies the credential and checks rerun ownership. Review the
   [grant migration and rollback procedure](gcp-route-csrf.md#refresh-build)
   before changing the model, registry or images.
5. **Done for the TiBuild write path:** the machine and privileged routes call
   the unified authorization service (`extAuth` → `authzd`, `ee-authz`
   namespace) with `AUTHZD_DECISION_MODE=enforce`, `failOpen: false` and a
   per-path capability check from the registry. The production registry at
   `apps/gcp/authzd/registry/registry-v1.json` is maintained with the Gateway
   settings and checked by `scripts/check_authz_registry.sh`. Authzd denies
   unregistered requests in enforce mode. Other
   services and the surfaces deliberately left to their own model are recorded
   in `PingCAP-QE/ee-apps` `docs/authz/deferred-scope.md`.
6. **Separately:** fix service-side authorization for `chatops-lark`, the token
   broker's fail-open policy, `ci-dashboard` row-level access and `dl` KS3
   allowlists. These are not Gateway policy work.

## TiRelease hostname cutover

Prod2 TiRelease now uses `prow.pingcap.net`. The dual-host checks below applied
before removal of the old TiBuild route. The
Gateway accepting the `prow.pingcap.net` JWT audience does not establish that
authzd authorizes that hostname: registry matching requires the exact host,
route, method and path. This is a configuration/code finding, not evidence of
an observed production failure.

1. The cutover added aliases for all 22 TiBuild machine rules, preserving
   checks, mode, route, method, path and priority. At that point the registry
   contained 22 rules per TiBuild hostname and one GitHub token broker rule.
   Update any current hostname aliases directly in
   `apps/gcp/authzd/registry/registry-v1.json`.
2. Deploy an authzd image that supports JWT audience lists together with
   `apps/gcp/authzd/credential-modes.json`. Its machine mode must accept both
   `prow.tidb.net` and `prow.pingcap.net`; the browser audience remains separate.
   The Gateway and TiBuild service already accept both, but authzd validates
   the token independently. A hostname rule alone cannot make a new-audience
   token pass. Credential modes are public trust configuration in a generated
   ConfigMap; the OpenFGA API credential remains in `authzd-config`.
   Let Flux reconcile the GCP authzd change. Its generated ConfigMap name
   includes a content hash, so the changed volume reference rolls the
   deployment. authzd parses the registry at process startup; a ConfigMap
   comparison alone does not prove both processes loaded it. Require the
   rollout, both ready replicas, and their mounted ConfigMap to match:

   ```bash
   gcp_context=gke_pingcap-testing-account_us-central1-c_prow
   authz_kubectl() { kubectl --context "$gcp_context" -n ee-authz "$@"; }
   authz_kubectl rollout status deployment/authzd --timeout=120s
   authz_kubectl get deployment authzd -o json | jq -e '
     .status.observedGeneration >= .metadata.generation and
     .spec.replicas == 2 and .status.replicas == 2 and
     .status.updatedReplicas == 2 and .status.readyReplicas == 2 and
     .status.availableReplicas == 2'
   registry_cm=$(authz_kubectl get deployment authzd -o json |
     jq -r '.spec.template.spec.volumes[] | select(.name == "registry") | .configMap.name')
   diff -u <(jq -S . apps/gcp/authzd/registry/registry-v1.json) \
     <(authz_kubectl get configmap "$registry_cm" -o json |
       jq -r '.data["registry-v1.json"]' | jq -S .)
   credential_cm=$(authz_kubectl get deployment authzd -o json |
     jq -r '.spec.template.spec.containers[] | .env[] | select(.name == "AUTHZD_CREDENTIAL_MODES") | .valueFrom.configMapKeyRef.name')
   authz_kubectl get configmap "$credential_cm" -o json | jq -e '
     .data["credential-modes.json"] | fromjson |
     .machine.audiences == ["prow.tidb.net", "prow.pingcap.net"]'
   authz_kubectl get pods -l app=authzd -o json | jq -e --arg cm "$registry_cm" --arg credentials "$credential_cm" '
     [.items[] | select(.metadata.deletionTimestamp == null)] |
     length == 2 and all(.[];
       .status.phase == "Running" and
       any(.status.conditions[]?; .type == "Ready" and .status == "True") and
       any(.spec.volumes[]; .name == "registry" and .configMap.name == $cm) and
       any(.spec.containers[].env[]?;
         .name == "AUTHZD_CREDENTIAL_MODES" and .valueFrom.configMapKeyRef.name == $credentials))'
   ```

   Stop if any check fails. Keep `AUTHZD_DECISION_MODE=enforce`; readiness
   alone does not verify a caller's JWT configuration or OpenFGA grant.
3. Use TiRelease's existing service account
   `tirelease-tibuild-client@pingcap-testing-account.iam.gserviceaccount.com`.
   Select a read that this identity already succeeds at on the old domain,
   such as `GET /tibuild/api/v2/devbuilds/<TiRelease-owned-build-id>`. Mint an
   ID token with the matching audience for each host using the existing
   identity, and require HTTP 200 on both domains without following redirects.
   If existing impersonation access is available, for example:

   ```bash
   # Substitute an existing build that TiRelease may read; do not create a build.
   read_path='/tibuild/api/v2/devbuilds/<TiRelease-owned-build-id>'
   for host in prow.tidb.net prow.pingcap.net; do
     token=$(gcloud auth print-identity-token \
       --impersonate-service-account=tirelease-tibuild-client@pingcap-testing-account.iam.gserviceaccount.com \
       --audiences="$host" --include-email) || break
     status=$(printf 'header = "Authorization: Bearer %s"\n' "$token" |
       curl --config - --silent --show-error --max-time 30 \
         --output /dev/null --write-out '%{http_code}' "https://$host$read_path")
     unset token
     printf '%s: HTTP %s\n' "$host" "$status"
     [ "$status" = 200 ] || break
   done
   ```

   Require both successes, then correlate the probe window with authzd
   decisions for the same principal and capability: `outcome=allow`,
   `reason_code=authorized`, and `would_deny=false`. A 401/403/404, redirect,
   missing decision, or decision from a different identity does not pass this
   gate. Check authzd's own JWT audience configuration as well as the Gateway
   if the new audience fails. Do not add grants to make a probe pass.
4. Only after recording that evidence, change the main and webhook TiRelease
   `baseURL`, `audience` and `ociFileserverURL` in a separate Prod2 cutover.
   The OCI fileserver has its own authorization path, so verify an existing
   TiRelease artifact download on its new URL as well. Retain the old-host
   rules for rollback; revert the client URLs and audience if cutover fails.

## Regression guard

`scripts/check_gcp_route_csrf.sh` asserts that the TiBuild browser policy stays
OIDC-only (no JWT provider, no `passThroughAuthHeader`), that the machine route
still requires a verified JWT and still calls `authzd` with `failOpen: false`,
that the documented privileged prefixes are all on the machine route, that
machine writes stay on the JWT route, that both routes match the exact DevBuild
create path with Bearer taking precedence, that every browser rule strips the
client's `X-User-*` headers, and that the API NetworkPolicy admits exactly the
reviewed namespaces. It also checks the rendered Portal route, OIDC, required JWT
and Workspace restriction with `scripts/check_ee_portal_routes.sh`. Extend that script when a new protected route is added.

`scripts/check_ci_dashboard_auth_config.sh` separately guards Dashboard's Google
identity forwarding and unchanged browser policy targets. The **prepared Phase C**
contract retains the dedicated hash-config ExternalSecret, its registration and
exact unique required app-only env reference. Only that validated slot is exempted
from recursive source/effective consumer checks; other fields, jobs, workers,
envFrom and ConfigMap/prefix indirection remain forbidden. Exactly the two approved
8+9 same-URL GET/Header routes are required, including exact rewrites, annotations
and effective policy isolation; additional unapproved Dashboard routes remain
forbidden.
Mutation tests in `scripts/tests/test_ci_dashboard_auth_config.py` run in CD Test.
Future changes require reviewed expectations and regressions, not phase switches
or disabled checks. Static checks do not establish live Secret equality, real-Key
acceptance, Google refresh or data-plane behavior; use the separately authorized
activation and CI-passable rollback described in the runbook.
