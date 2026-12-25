# GCP browser-route CSRF protection

The route-level Envoy Gateway `SecurityPolicy` resources for EE Portal, TiBuild
v2 and CI Dashboard enforce CSRF with `csrf: {}`. Protection on the Portal route
does not cover requests matching the separate `/tibuild` route. Portal and
TiBuild keep separate policy-scoped sessions. Dashboard is currently
read-only, but uses the same guard without an application token framework.
Publisher is not part of this surface: it has no HTTPRoute on this cluster and is
reached only in-cluster as `http://publisher.publisher.svc`.

## Browser requests

Envoy checks POST, PUT, PATCH and DELETE, including bodyless POST requests.
The source must match the destination host and port. It uses `Origin` first,
falling back to `Referer` only when `Origin` is absent. Missing both headers,
`Origin: null`, and a different host/port are rejected with 403. Envoy compares
host and port, not scheme; this does not protect against same-origin XSS.
No additional origins or shadow mode are configured. GET/HEAD and OIDC GET
callbacks remain unaffected. The static EE Portal serves only GET/HEAD on
`/web`. The old `/ee/api/tibuild/v2/*` alias stays removed. The TiBuild browser route accepts reads and
`POST /tibuild/api/v2/devbuilds` without a matching Bearer header. The shared
Gateway SecurityPolicy calls authzd after OIDC, then forwards traffic to
TiBuild on port 80. TiBuild verifies the browser ID token and validates the
build inputs. The registry evaluates
registered browser reads against `capability:tibuild.devbuild.read` in
`observe` mode and records would-deny decisions. The create POST enforces
`capability:tibuild.devbuild.create`.
The browser `/tibuild` SecurityPolicy is OIDC-only: it has no JWT provider and
no `passThroughAuthHeader`, so a non-canonical `Authorization` header cannot
skip the OIDC login. Bearer clients must use the machine route below.

Cluster-local callers in the namespaces allowed by NetworkPolicy can also
create builds on port 80 with a verified browser ID token. These direct
requests do not pass through Gateway CSRF or authzd. Machine calls on the
same port still use their existing credential and allowlist checks.

## Scenario reruns

Use `POST /tibuild/api/v2/builds/{scenario}/{id}/rerun`. Each POST prefix
preserves the ID and suffix, and authzd registers only create and rerun for
that prefix. Browser reruns require the same OIDC, CSRF and authorization
checks as creation. TiBuild must match the stored scenario to the URL before
dispatch. The old DevBuild rerun path has no registry entry.

| Scenario | Browser check | Browser port | Machine check on port 80 |
| --- | --- | --- | --- |
| dev | `capability:tibuild.devbuild.create#create` | 80 | `capability:tibuild.devbuild.create#create` |
| hotfix | `tibuild_scenario:hotfix#access` | 8081 | `capability:tibuild.devbuild.create#create` |
| gsa | `tibuild_scenario:gsa#access` | 8081 | `capability:tibuild.devbuild.create#create` |
| refresh | `tibuild_scenario:refresh#access` | 8081 | Denied |

A matching Bearer header selects the machine policy even when browser cookies
are present. Coordinate the Gateway and TiBuild changes before moving clients
to the scenario URLs. There is no legacy rerun fallback.

## Refresh Build

On `prow.pingcap.net`, the browser route for `/tibuild/api/v2/builds/refresh`
shares OIDC and CSRF with DevBuild. Authzd enforces `tibuild_scenario:refresh#access`
for GET and POST on the collection, GET on `/{id}`, and POST on `/{id}/rerun`.
The POST prefix preserves the ID during rewriting. Other paths or methods
have no grant. Bearer requests select the machine policy, which has no Refresh
registry entry and denies them. Only the internal Gateway reaches port 8081.
TiBuild must also reject Refresh through port 80 and legacy DevBuild paths.

### Deployment and rollback

1. Sync the GCP listener and Gateway configuration, then the matching
   `PingCAP-QE/ci` triggers with label `type=tibuild-refresh`. The listener
   verifies the existing HMAC before testing `net.pingcap.tibuild.refresh.push`
   and signed `tibuild.scenario == 'refresh'`. CI uses the official branch
   push destination. No registry override is accepted.
2. Upgrade TiBuild and Portal from `PingCAP-QE/ee-apps`. Confirm the deployed
   OpenFGA model defines `tibuild_scenario.access` via `browser_builder`.
   Check that an authenticated account without a grant is denied on all
   four operations, including accounts with GSA or hotfix grants.
3. For each approved Workspace account, add a tuple to the deployment's
   private reviewed grant source with user `user:google/email/<lowercase-email>`,
   relation `browser_builder` and object `tibuild_scenario:refresh`. Review the
   `tuple-sync --object-type tibuild_scenario --relation browser_builder --dry-run`
   plan against the complete scenario snapshot, including existing GSA and
   hotfix grants, before applying it.
   Keep actual identities outside Git. Revoke only the Refresh tuples to
   disable access before rolling back the sender, then the receiver.
4. Verify an authorized same-origin request creates the intended official
   branch build and no ordinary simulated build. Inspect PipelineRuns because
   the listener can return 202 for a filtered event. Check that a foreign
   Origin, duplicate session cookies and a Bearer token each fail.

## Machine requests

TiBuild also has a `machine-access.yaml` route on the **same URL** with an
additional `Authorization: Bearer ...` header match on the exact create POST.
Both create rules match the same path and method. Gateway API header match
precedence selects the Bearer rule when it matches. The machine route has a
separate JWT-only SecurityPolicy with `optional: false`, Google's issuer/JWKS and the API
audience `prow.pingcap.net`. This route deliberately has no CSRF policy: clients
such as production Tirelease (`apps/prod2/tirelease/configmaps.yaml`, which sets
`baseURL: https://prow.pingcap.net/tibuild`) do not send browser Origin headers.

The header only selects a route; it does **not** authenticate the request. An
invalid, expired, wrongly signed or wrong-audience token is rejected, even if the
request carries valid OIDC cookies. There is no OIDC fallback on the machine
route. This preserves Bearer clients without exempting arbitrary
Authorization-bearing requests on a cookie-authenticated route. Browser cookies
alone always use the CSRF-protected route. Machine clients must use the direct
`/tibuild` URL. This separates credential modes, not an account/service-account
allowlist; principal authorization is tracked separately.

Privileged paths (`/tibuild/api/v2/publish`, `/hotfix`, `/artifact`) are served by
a longer-prefix route (`tibuild-v2-privileged`) that shares the machine policy, so
an OIDC cookie alone cannot reach them: the JWT provider has `optional: false`, so
the request is rejected before authorization runs. Do not make JWT optional on a machine
route, attach OIDC to it, or add a wildcard CSRF origin to the browser policy.

## Verification and rollout

Run the manifest regression guard (also run by the apps CD Test job):

```sh
bash scripts/check_gcp_route_csrf.sh
```

Render the affected Kustomize packages and validate SecurityPolicies against the
pinned Envoy Gateway v1.9.3 CRD. In a non-production environment, verify:

- Browser creation and scenario reruns reject foreign, absent and null
  origins. Verify matching Origin and the Referer fallback. Confirm the old
  rerun path is denied even with machine credentials.
- Valid machine JWTs reach the create API without Origin. A matching Bearer
  header with an invalid or expired JWT is rejected, even with browser cookies.
- Adding a dummy Bearer header cannot bypass CSRF/authentication. Matching Origin
  cannot make invalid JWT authentication succeed.
- Dashboard GET, the Portal, and OIDC GET callbacks/login still work.

Stage the authzd credential mode and registry and verify both replicas before
applying the browser external-authorization policy. Sync the Gateway route,
SecurityPolicy and NetworkPolicy before updating to the TiBuild image that
accepts browser creates on port 80.

In staging, verify that a Pod from an allowed namespace can authenticate
with a valid browser ID token on the direct create path and that machine
authentication on port 80 continues to work. Verify ingress remains limited to
the reviewed namespaces. Apply the reviewed OpenFGA caller grants for
`capability:tibuild.devbuild.create` and verify that only granted users can
submit through the Gateway. Verify that browser reads with and without a read
grant succeed, and review the observed would-deny decisions for accounts
missing a grant before changing browser reads to enforce mode. Keep create
enforcement in place throughout the rollout. An authzd transport failure
returns 503 for both reads and creation. A would-deny result from a browser
read check, including an OpenFGA evaluation error, is logged and allowed.
Do not trigger real builds or publishing operations as production security probes.
After an authorized rollout, check all affected SecurityPolicies are Accepted,
verify the live Envoy configuration selects the required-JWT routes ahead of the
browser fallback, and repeat safe browser/login/read smoke checks. A manifest or
local filter test is not proof of live enforcement or completed rescanning.
Track Helix finding `95054e85-c1c8-4827-acff-cc1f5ee1538f` through deployment and
rescan separately; the Publisher part of that finding is closed by removing the
route instead of hardening it, and authentication/identity authorization remains
a separate finding.
