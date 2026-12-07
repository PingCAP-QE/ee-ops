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
2. **Authorization is layered.** The Gateway enforces route-level principal
   allowlists; the unified authorization service (`authzd` + OpenFGA,
   `apps/gcp/authzd`) decides what a machine caller may do on a given path and
   capability; and the service enforces object-level ownership, tenant
   isolation and business roles that neither of the other two can see.
   Removing one layer must not leave the next one failing open.
3. **Two credential modes, never mixed.** A browser route is OIDC-only. A
   machine route is JWT-only and selected by an `Authorization: Bearer ...`
   header match. Do not put optional JWT or `passThroughAuthHeader` on a
   browser route: a non-canonical Authorization header must not skip OIDC.
4. **Identity comes from the Gateway.** A service may trust `X-User-*` only if
   the Gateway stripped client-supplied values and injected verified claims.
   Until that normalizer exists, a service must not treat request headers as an
   authenticated identity.
5. **Public routes are explicit.** A route is public only when listed in
   "Public allowlist" below. Every other public HTTPRoute needs a
   `SecurityPolicy`.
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
| `prow.tidb.net/tibuild` (browser) | OIDC + CSRF | `tibuild-v2-oidc`; no JWT, no `passThroughAuthHeader`. **Reads only** (`GET/HEAD/OPTIONS`); every mutating method is served by the machine route |
| `prow.tidb.net/tibuild` (`Authorization: Bearer`) | JWT + allowlist, then `authzd` | `tibuild-v2-machine-jwt`; service accounts only, then a per-path capability check in OpenFGA (`apps/gcp/authzd/registry/`). `extAuth` fails closed (`failOpen: false`, 503 on error); a path the registry does not list is denied |
| `tibuild/api` in-cluster (`v2-tibuild-v2.tibuild.svc`) | NetworkPolicy + service authz | Ingress only from `infra` (Gateway), `tibuild`, `chatops-lark`, `ee-cd` (Tekton delivery tasks, which present a service-account token). The policy is declared but **not enforced** today (see principle 6), so `tibuild`'s own `authorization.mode: enforce` plus its principal allowlist is what refuses a direct caller |
| `prow.tidb.net/dashboard/` | OIDC + CSRF | CI Dashboard |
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

Everything else needs OIDC or JWT.

## Gaps that are not Gateway-only

- **`b8720cf0` privileged operations.** Done at the Gateway:
  `tibuild-v2` publish/hotfix/artifact/tidbcloud paths and every mutating method
  under `/tibuild` are served by the JWT-only route allowlisted to the
  automation service accounts (`privileged-access.yaml`), and that policy calls
  `authzd` for the per-path capability check; the browser route is reads only.
  `chatops-lark` sender authorization and the token broker's fail-open policy
  are service-side checks and cannot be expressed by an HTTP SecurityPolicy.
- **`615a8b6d` client-supplied identity.** `tibuild-v2` read `X-User-*` without
  the Gateway setting or stripping them. All three layers now close it: the
  mutating path is JWT-only, where `claimToHeaders` writes the claims Envoy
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
3. **Done:** the TiBuild browser route is read-only. `GET/HEAD/OPTIONS` stay on
   the OIDC route; `POST/PUT/PATCH/DELETE` under `/tibuild` are served by the
   machine-only route (`tibuild-v2-privileged`), together with the privileged
   prefixes (`/api/v2/publish|hotfix|artifact|tidbcloud`). The two method sets are
   disjoint on purpose: Envoy Gateway orders same-path routes by path length and
   header count, not by method, so a method-less browser rule would tie with the
   write rule. The `hd=pingcap.com` fallback is gone from both machine routes
   (this one and the token broker); only the service accounts in their policy are
   allowed.
4. **Partially done:** the browser route now removes the client-supplied
   `X-User-*` headers (`RequestHeaderModifier` on every rule). Injecting verified
   claims from the OIDC session is still deferred: with the browser route
   read-only and the Portal unexposed, no browser-facing service currently acts
   as the user. The machine routes do get verified claims as headers
   (`claimToHeaders` on the `google` provider); the second half of the normalizer
   becomes relevant again only if a browser-facing service needs to authorize a
   person.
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

## Regression guard

`scripts/check_gcp_route_csrf.sh` asserts that the TiBuild browser policy stays
OIDC-only (no JWT provider, no `passThroughAuthHeader`), that the machine route
still requires a verified JWT and still calls `authzd` with `failOpen: false`,
that the documented privileged prefixes are all on the machine route, that
`/tibuild` serves mutating methods there and only there, that every browser rule
strips the client's `X-User-*` headers, and that the API NetworkPolicy admits
exactly the reviewed namespaces. It also fails if an `ee-portal` route
reappears. Extend that script when a new protected route is added.
