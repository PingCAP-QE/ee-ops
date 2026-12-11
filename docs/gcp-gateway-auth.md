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
   Dashboard retains its existing independent Google verifier; the planned
   finite machine API exception below would also authenticate in the backend.
2. **Authorization is layered.** The Gateway enforces route-level principal
   allowlists; the unified authorization service (`authzd` + OpenFGA,
   `apps/gcp/authzd`) decides what a machine caller may do on a given path and
   capability; and the service enforces object-level ownership, tenant
   isolation and business roles that neither of the other two can see.
   Removing one layer must not leave the next one failing open.
3. **Two credential modes, never mixed.** A browser route is OIDC-only. A
   machine route is JWT-only and selected by an `Authorization: Bearer ...`
   header match, except the future narrowly scoped Dashboard backend-API-key
   routes described below (not registered in current Phase B). Do not put
   optional JWT or `passThroughAuthHeader` on a browser route: a non-canonical
   Authorization header must not skip OIDC.
4. **Identity comes from the Gateway.** A service may trust `X-User-*` only if
   the Gateway stripped client-supplied values and injected verified claims.
   Until that normalizer exists, a service must not treat request headers as an
   authenticated identity.
5. **Public routes are explicit.** A route is public only when listed in
   "Public allowlist" below. Every other public HTTPRoute needs a
   `SecurityPolicy`, or an explicitly reviewed backend-authenticated exception.
   The planned Dashboard exception below is not a public allowlist entry and
   current Phase B exempts no new active route.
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

| Route | Auth | Notes |
| --- | --- | --- |
| `prow.tidb.net/` (`prow` HTTPRoute) | Public allowlist | Prow Deck UI; upstream parity |
| `prow.tidb.net/hook` | Public + Prow HMAC | GitHub webhook |
| `prow.tidb.net/ti-community-owners`, `/tichi` | Public allowlist | Prow plugins |
| `prow.tidb.net/tibuild` (browser) | OIDC + CSRF + `authzd` | `tibuild-v2-oidc`; no JWT, no `passThroughAuthHeader`. Reads (`GET/HEAD/OPTIONS`) and exact `POST /tibuild/api/v2/devbuilds` without a matching Bearer header. The POST enforces `tibuild.devbuild.create` in OpenFGA. Registered browser reads evaluate `tibuild.devbuild.read` in observe mode. |
| `prow.tidb.net/tibuild` (`Authorization: Bearer`) | JWT + allowlist, then `authzd` | `tibuild-v2-machine-jwt`; service accounts only, then a per-path capability check in OpenFGA (`apps/gcp/authzd/registry/`). `extAuth` fails closed (`failOpen: false`, 503 on error); a path the registry does not list is denied |
| `tibuild/api` in-cluster (`v2-tibuild-v2.tibuild.svc`) | NetworkPolicy + service authz | Ingress only from `infra` (Gateway), `tibuild`, `chatops-lark`, `ee-cd` (Tekton delivery tasks, which present a service-account token). The policy is declared but **not enforced** today (see principle 6), so `tibuild`'s own `authorization.mode: enforce` plus its principal allowlist is what refuses a direct caller |
| `prow.tidb.net/dashboard/` (also `prow.pingcap.net`) | OIDC + CSRF, then backend Google ID-token validation | CI Dashboard; existing browser and flaky-read routes unchanged |
| `prow.tidb.net/tekton` | OIDC + CSRF | Tekton Dashboard |
| `prow.tidb.net/dl` | Public allowlist | Public artifact downloads; target allowlist in `dl` |
| `prow.tidb.net/jenkins` | Public allowlist | Community read-only Jenkins |
| `cla.pingcap.net/` | Public app auth | CLA signature flow |
| `prow.tidb.net/*` catch-all | Public allowlist | GKE → Envoy forwarder; host/path routing only |
| `*/eg-healthz` | Internal | Envoy health check |

No public HTTPRoute exists for `publisher` (removed), `ee-portal`,
`cloudevents-server`, `mac-builder-operator` log API or `vector_search`. Those
services are ClusterIP-only; Gateway policy does not apply. If one is exposed
later, add a route and a policy in the same change.

`ee-portal` is **not expected back**: its route authorized any OIDC employee
with no principal allowlist, and its TiBuild pages only called
`/tibuild/api/v2`. It was removed on 2026-12-02 together with its deployment and
its namespace entry in the `tibuild` NetworkPolicy; a browser deployment would
need its own authorization model before a route is added.

`authzd` itself is internal: it is reached only over gRPC from the `eg-internal`
data plane (`apps/gcp/authzd/network.yaml`) and has no HTTP route.

## Public allowlist

These are intentionally reachable without Gateway authentication:

- Prow Deck `/`, `/hook`, `/ti-community-owners`, `/tichi` (open-source CI).
- `/config`, `/prowjobs.js`, `/tide-history.js` (upstream Prow parity; accepted
  risk, no credential values).
- `/jenkins` (community read-only).
- `/dl` downloads (target allowlist bounds what can be fetched).
- `cla.pingcap.net` signature flow.
- `eg-healthz`.

Everything else needs OIDC or JWT, or a separately reviewed backend-authenticated
exception. Current Dashboard Phase B introduces no new active route exemption.

## Planned exception: Dashboard backend-authenticated machine API

**No machine routes in current Phase B.** Phase A merged in
[#3070](https://github.com/PingCAP-QE/ee-ops/pull/3070), registering only
`apps/gcp/ci-dashboard/api-clients-secret.yaml`, a dedicated hash-config
ExternalSecret. Phase B adds only one required app env,
`CI_DASHBOARD_API_CLIENTS_JSON`, with exact `valueFrom.secretKeyRef` name
`ci-dashboard-api-clients` and key `clients.json`, without literal or `optional`.
No job/worker, other app field, envFrom or ConfigMap/prefix consumer is permitted.
Source preparation is not authorization to merge the actual PR or activate
production.

The supporting Dashboard 1.10.5 backend is already deployed with image
`v2026.12.6-27-g5872ba76` (ee-apps #1072/#1074, ee-ops #3073). Primary-domain
Google-authenticated Flaky/Utilization smoke and invalid-key/no-Google-fallback
checks passed; this is not real-key acceptance. Phase B has not been deployed
and machine routes remain absent. Authenticated alias-host and OAuth
refresh-across-expiry checks remain untested.

Approved provisioning created raw caller Secret `flaky-dashboard-api-key` v1
and hash-config Secret `ci-dashboard-api-clients` v1. At
**2026-12-10T09:24:16Z**, the reviewed private procedure verified exact intended
version/target payload equality without decoding Kubernetes values or disclosing
credentials/hashes. This operator-executed check is not independent live or
per-Pod API acceptance. The [runbook](credential-rotation/dashboard-api-key.md)
records owner/expiry, the accepted same-project inherited readers, dedicated
Secret-level reader (no VM binding or SA JSON key), and private equality check.

Before Phase B deployment, prove approved version/target/literal-key equality
without disclosing values or hashes. After explicit actual-PR merge authorization,
replace both app Pods/all serving replicas with both machine routes still absent.
Only after actual real-key positive/negative checks on every app Pod and unchanged
Google/Utilization checks may separately reviewed and explicitly merge-authorized
Phase C register `ci-dashboard-machine-api` and `ci-dashboard-machine-flaky-pages`.

The planned ceiling is `prow.tidb.net`, parent `infra/eg-internal`, and 17 Exact
GET matches: eight `/api/v1/flaky/...` reads plus `/api/v1/pages/flaky` and eight
concrete Flaky JSON sections. The runbook's literal list is canonical. HTTPRoute
allows at most 16 rules, so this uses two future routes (8 direct + 9 page reads).
External `/dashboard-api/v1/...` would rewrite to matching internal `/api/v1/...`
on `ci-dashboard:80`, preserving query parameters. No wildcard, prefix, parameter
template, browser/UI-shell, filters/freshness/status/cost/utilization or write
permission is implied. Endpoint access does not provide repo/team row isolation.

Each future route's `authz.pingcap.net/exempt` annotation must document backend
independent per-client key authentication and exact GET authorization, including
direct Service/Pod requests, not anonymous access. An annotation does not
implement this boundary or authorize other routes or client-supplied identities.
Only `X-CI-Dashboard-API-Key` selects machine authentication; a machine client
is not an employee identity. Hashes, expiries and exact permissions would come
from the required app-only config added in Phase B. No gateway raw-key list,
Google session policy, `passThroughAuthHeader`, CSRF attachment or automatic retry is planned on these
routes. Existing browser OIDC/CSRF, identity-token forwarding/encryption and
Utilization email authorization remain unchanged. API config errors fail closed
for key requests without changing Google traffic/shared readiness; readiness
alone cannot prove API config validity.

Flux/Helm/Envoy do not reconcile atomically. Current guards enforce Phase B;
future Phase C expectations/tests need reviewed changes, not phase flags or
disabled checks. Use separate authorization for each production action and the
runbook's all-replica lifecycle and both-routes-first rollback. The low-frequency caller
agreement is not a server-enforced limiter.

## Gaps that are not Gateway-only

- **`b8720cf0` privileged operations.** Done at the Gateway:
  `tibuild-v2` publish/hotfix/artifact/tidbcloud paths use the JWT-only policy
  (`privileged-access.yaml`). That policy calls `authzd` for the per-path
  capability check. The sole browser write is DevBuild creation.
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
- **`tibuild` in-service authorization.** The Gateway and `authzd` decide what a
  machine caller may do on a path; the service keeps the per-build ownership
  rule and the `authorization.mode` gate. Deployed modes are `enforce`
  (`apps/gcp/tibuild/v2/external-secret-config.yaml` and
  `apps/gcp/authzd/workload.yaml`), but an unset or misspelled mode used to be
  read as "allow every mutation" (`PingCAP-QE/ee-apps` `tibuild/pkg/authz`).
  That is being fixed to fail closed; until the fix ships, the configuration is
  the only thing holding the ClusterIP path, because the NetworkPolicy above
  does not filter yet.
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
   it authorized any OIDC employee with no principal allowlist. It is not coming
   back: the Portal is reachable only in-cluster, and a browser deployment would
   need its own authorization model first.
3. Browser `GET/HEAD/OPTIONS` and browser DevBuild creation share the OIDC
   SecurityPolicy and OAuth session. Its authzd route ID is
   `tibuild-v2-browser`. The registry observes the OpenFGA check for reads and
   enforces the create capability on the exact POST. With a matching Bearer
   header, the exact machine create route takes precedence. Other writes and the
   privileged prefixes (`/api/v2/publish|hotfix|artifact|tidbcloud`) use the
   JWT-only route.
4. **Done:** the browser route strips client-supplied `X-User-*` headers on
   every rule. TiBuild verifies the forwarded OIDC ID token and uses the
   verified email as the creator. The Gateway forwards browser and machine
   requests to the same Service on port 80. Cluster-local callers in the
   NetworkPolicy's allowed namespaces can also create with a verified browser
   ID token on this port without a Gateway authzd decision. The UI reports
   refused or unavailable Gateway authorization after submission.
   Machine routes use JWT claims and `authzd`, and existing service accounts
   retain their in-service policy.
5. **Done for the TiBuild write path:** the machine and privileged routes call
   the unified authorization service (`extAuth` → `authzd`, `ee-authz`
   namespace) with `AUTHZD_DECISION_MODE=enforce`, `failOpen: false` and a
   per-path capability check from the registry. The vendored copy under
   `apps/gcp/authzd/registry/` is pinned to a `PingCAP-QE/ee-apps` revision
   (`registry/SOURCE`, checked by `scripts/check_authz_registry_pin.sh`), so a
   route that is not registered is denied rather than silently allowed. Other
   services and the surfaces deliberately left to their own model are recorded
   in `PingCAP-QE/ee-apps` `docs/authz/deferred-scope.md`.
6. **Separately:** fix service-side authorization for `chatops-lark`, the token
   broker's fail-open policy, `ci-dashboard` row-level access and `dl` KS3
   allowlists. These are not Gateway policy work.

## TiRelease hostname cutover

Keep Prod2 TiRelease on `prow.tidb.net` until all gates below pass. The
Gateway accepting the `prow.pingcap.net` JWT audience does not establish that
authzd authorizes that hostname: registry matching requires the exact host,
route, method and path. This is a configuration/code finding, not evidence of
an observed production failure.

1. Add aliases for all 22 TiBuild machine rules in
   `PingCAP-QE/ee-apps/authzd/policies/registry-v1.json`, preserving the old
   rules. Only the alias ID and host change; checks, mode, route, method, path
   and priority stay identical. Merge that source change first, then copy the
   reviewed registry here and update `apps/gcp/authzd/registry/SOURCE` to the
   exact source commit. `scripts/check_authz_registry_pin.sh` must pass before
   merging the GitOps change. The resulting registry has 45 rules: 22 per
   TiBuild hostname and the unchanged GitHub token broker rule.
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
reviewed namespaces. It also fails if an `ee-portal` route
reappears. Extend that script when a new protected route is added.

`scripts/check_ci_dashboard_auth_config.sh` separately guards Dashboard's Google
identity forwarding and unchanged browser policy targets. Current **Phase B**
requires the dedicated hash-config ExternalSecret, its registration and the exact
unique required app-only env reference. Only that validated env slot is exempted
from recursive source/effective consumer checks; all other app fields, jobs,
workers, envFrom and ConfigMap/prefix indirection remain forbidden, as do new
effective Dashboard machine routes. Mutation tests in
`scripts/tests/test_ci_dashboard_auth_config.py` run in CD Test. Future Phase C
must update expectations and regressions through review for the eventual exact
8+9 route contract/policy isolation; there are no phase switches or check-disabling
exceptions. Static checks do not establish live Secret existence/version/payload
equality, real-key acceptance, Google session refresh or effective data-plane
behavior.
