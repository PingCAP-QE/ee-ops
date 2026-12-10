# GCP browser-route CSRF protection

The route-level Envoy Gateway `SecurityPolicy` resources for EE Portal, TiBuild
v2 and CI Dashboard enforce CSRF with `csrf: {}`. Protection on the Portal route
does not cover requests matching the separate `/tibuild` route. Only Portal and
TiBuild explicitly share the `ee-apps-*` cookie names. Dashboard is currently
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
callbacks remain unaffected. The EE Portal route (and its `/ee/api/tibuild/v2/*`
alias) is removed from this repo. The TiBuild browser route accepts reads and
`POST /tibuild/api/v2/devbuilds` without a matching Bearer header. The listener
on port 8081 verifies the forwarded browser ID token and validates the build
inputs. The shared
Gateway SecurityPolicy calls authzd after OIDC. The registry evaluates
registered browser reads against `capability:tibuild.devbuild.read` in
`observe` mode and records would-deny decisions. The create POST enforces
`capability:tibuild.devbuild.create`.
The browser `/tibuild` SecurityPolicy is OIDC-only: it has no JWT provider and
no `passThroughAuthHeader`, so a non-canonical `Authorization` header cannot
skip the OIDC login. Bearer clients must use the machine route below.

## Machine requests

TiBuild also has a `machine-access.yaml` route on the **same URL** with an
additional `Authorization: Bearer ...` header match on the exact create POST.
Both create rules match the same path and method. Gateway API header match
precedence selects the Bearer rule when it matches. The machine route has a
separate JWT-only SecurityPolicy with `optional: false`, Google's issuer/JWKS and the API
audience `prow.tidb.net`. This route deliberately has no CSRF policy: clients
such as production Tirelease (`apps/prod2/tirelease/configmaps.yaml`, which sets
`baseURL: https://prow.tidb.net/tibuild`) do not send browser Origin headers.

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

- DevBuild creation with a browser session rejects foreign, absent and null
  origins. Verify matching Origin and the Referer fallback. DevBuild rerun
  still requires machine credentials.
- Valid machine JWTs reach the create API without Origin. A matching Bearer
  header with an invalid or expired JWT is rejected, even with browser cookies.
- Adding a dummy Bearer header cannot bypass CSRF/authentication. Matching Origin
  cannot make invalid JWT authentication succeed.
- Dashboard GET, the Portal, and OIDC GET callbacks/login still work.

Stage the authzd credential mode and registry and verify both replicas before
applying the browser external-authorization policy. Apply the TiBuild NetworkPolicy
and verify the dedicated port 8081 rule restricts traffic to the `eg-internal`
Envoy Pods before deploying the TiBuild image that opens the listener. The
previous image ignores the new environment variable and has no listener on that
port. Browser creation stays unavailable until the new image lands. Reads and
machine traffic continue using port 80.

In a staging rollout, verify the Envoy Pods can connect to 8081 while a Pod
permitted on port 80, such as a chatops-lark caller, cannot connect to it.
Verify that a create sent to port 80 with a browser ID token is refused and
that machine authentication on port 80 continues to work. Apply the reviewed OpenFGA
caller grants for `capability:tibuild.devbuild.create` and verify that only
granted users can submit. Verify that browser reads with and without a read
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
