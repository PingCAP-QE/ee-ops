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
`/web`. The old `/ee/api/tibuild/v2/*` alias stays removed.

## Refresh Build

The same authorization contract applies to Dev, Hotfix, GSA and Refresh.
On `prow.pingcap.net`, the Gateway preserves the path after removing
`/tibuild`. The browser policy requires OIDC and CSRF on writes. A Bearer
header selects the machine JWT policy even if the request carries cookies.
Both policies call authzd in enforce mode for the following operations.

| Method | External path | OpenFGA check |
| --- | --- | --- |
| GET, POST | `/tibuild/api/v2/builds/{scenario}` | `tibuild_scenario:<scenario>#access` |
| GET | `/tibuild/api/v2/builds/{scenario}/{id}` | same |
| POST | `/tibuild/api/v2/builds/{scenario}/{id}/rerun` | same |

All browser, machine and privileged routes forward to the existing
`tibuild-v2-browser-builds` Service on 8081. Only `eg-internal` Envoy pods
can reach this port. authzd enforces the registry for every API request.
TiBuild verifies forwarded credentials and checks the stored scenario and
human rerun owner. Retired web paths return a static 404 at the Gateway.

Setting `-gateway-build-addr=:8081` also isolates port 80. It requires
TokenReview and an exact per-account
`authorization.allow_routes` grant for each API call. ChatOps creates Dev
and Hotfix builds and bumps TiDB X tags. The delivery account has four
publish/notification writes and can poll an individual unit. Neither account
can rerun a build. Kubelet health probes remain anonymous.

GCP already sets the Gateway address. The new API image immediately
enforces isolation, so an image-only upgrade would reject Gateway requests
still reaching port 80. The previous image cannot serve every route on 8081.
Pin the compatible image together with the new routes and grants. Pause
submissions during reconciliation. Check the rendered configuration, both
replicas, both NetworkPolicies and Gateway traffic before resuming. Roll back
the image and configuration together.

Browser metadata uses the existing Workspace grant on
`tibuild_scenario:dev#access`. The machine capabilities endpoint still
requires `capability:tibuild.devbuild.read#read`.

### Grant migration

1. Export the current model ID, reviewed grant snapshot, routes and image
   digests. Inventory actual Dev, GSA and Hotfix callers, including the
   previous observed reads. Keep existing grants during the rollback window.
2. Publish the model from [ee-apps #1210](https://github.com/PingCAP-QE/ee-apps/pull/1210)
   to the same store. Pin the new ID through `AUTHZD_OPENFGA_MODEL_ID` in
   `authzd-config`. Restart authzd and verify every replica uses that ID.
   Publishing the model alone does not change the pinned ID.
3. In the private snapshot use `tibuild_scenario:dev`, `:gsa`, `:hotfix` and
   `:refresh` with the full object type on each entry. Keep existing GSA and
   Hotfix browser grants. Grant Dev to the Workspace team once. Its four
   browser checks use the stable subject and verified request-scoped team
   membership. Do not persist individual memberships. Keep email checks
   for GSA, Hotfix and Refresh. Use stable Google subjects for machines.

   | Principal | Relation |
   | --- | --- |
   | `team:google-workspace/pingcap.com#member` (Dev only) | `browser_builder` |
   | `user:google/email/<lowercase-email>` | `browser_builder` |
   | `workload:google/sub/<service-account-sub>` | `machine_builder` |

   Each grant covers reads and writes. Do not convert read-only access or
   observed traffic automatically. Leave Refresh empty until validation.
   The Gateway machine email allowlist remains an admission check shared
   with privileged APIs during migration. A listed address alone grants no
   build access. Retire that check only after verifying equivalent identity
   restrictions and OpenFGA coverage on every shared route.
4. Assign the following `machine_builder` tuples to the verified Google
   subjects for the two clients. The identity names below refer to the
   existing service accounts in `machine-access.yaml`. Preserve unrelated
   grants, including those for artifact operations.

   | Google service account | Scenario objects | Compatibility object |
   | --- | --- | --- |
   | `tirelease-tibuild-client` | `tibuild_scenario:hotfix`, `tibuild_scenario:gsa`, `tibuild_scenario:dev` | `tibuild_legacy:devbuilds` |
   | `tcms-tibuild-client` | `tibuild_scenario:dev` | None |

   TiRelease creates and polls failpoint builds in Dev and reads historical
   TICI builds there. Before deploying the TiRelease scenario client, sync
   the Dev grant to OpenFGA and verify that its service account can read
   an existing Dev build at `GET /tibuild/api/v2/builds/dev/{id}`.

   Neither receives Refresh. The compatibility grant allows machine GET and
   POST on `/api/v2/devbuilds` and GET on `/api/v2/devbuilds/{id}`. It is
   independent of the new scenario URLs and includes Dev, Hotfix and GSA
   through the legacy parameters. Only TiRelease retains this grant until
   it migrates. The legacy API excludes Refresh and rerun.

   [TCMS #6857](https://github.com/PingCAP-QE/test-infra/pull/6857) uses
   `/api/v2/builds/dev` for create, list and detail. Keep its Dev grant
   and revoke its `tibuild_legacy:devbuilds` tuple. Restore that tuple
   before rolling back to a TCMS client that uses the old API.

   Browser clients must use scenario URLs. Product metadata at
   `/api/v2/devbuilds/capabilities` retains its existing read policy.
   Generate the machine grants offline from ee-ops with the verified Google
   `sub` values as strings. Merge this array into the private snapshot,
   replacing only the two clients’ build grants. Never use the fragment as
   a complete snapshot.

   ```sh
   jq -n --arg tirelease "$TIRELEASE_SUB" --arg tcms "$TCMS_SUB" \
     -f scripts/tibuild_machine_grants.jq
   ```

5. Review a complete snapshot for both object types. Run the following
   from ee-apps/authzd at #1210 or later with the deployment's store settings. Check every
   deletion before applying the same command without `--dry-run`.

   ```sh
   go run ./cmd/tuple-sync --source file --snapshot "$REVIEWED_SNAPSHOT" \
     --object-type tibuild_scenario,tibuild_legacy --relation browser_builder,machine_builder --dry-run
   ```

   When migrating both clients, expect one addition (TiRelease Dev) and
   one deletion (TCMS legacy). If TCMS legacy access has already been
   revoked, expect only the TiRelease addition. Check for unrelated changes.

   Verify TCMS can list, read and create Dev builds and is denied on legacy
   build routes. Verify TiRelease can still read and create via the old API.
   Test each scenario URL against the matrix above, including denials.
   Verify a legacy-only identity cannot call scenario URLs and a scenario-only
   identity cannot use the old API.

### TiBuild event compatibility

The GCP listener requires a verified body with an explicit
`tibuild.scenario`. Before cutover confirm every producer uses the unified
`net.pingcap.tibuild.devbuild.*` types, including for reruns. PR events
allow Dev, Hotfix and GSA. Tag creation and ordinary pushes allow Dev and
Hotfix. Only the dedicated Refresh group accepts a Refresh branch push.
The legacy HTTP endpoints use the same producer as the scenario API.
Each group rejects registry overrides and supplies `extensions.scenario`
from the signed body. Refresh also rejects builder image overrides.
The GSA PR group selects only `fake-github-gsa`. Ordinary PRs select only
`fake-github-pr`.

An HTTP 202 can still indicate a filtered event. If reverting to a producer
that omits the scenario or emits legacy event types, restore Trigger-level
checks first, then the compatible listener, then the sender. Never point
the simplified triggers at a listener with a shared PR selector. Keep
signature verification enabled.

### Deployment and rollback

1. Prepare the model and grants above before GitOps reconciliation. Coordinate
   the cutover in a maintenance window. Old pods reject the new Gateway routes
   and new pods reject direct Google credentials on port 80. Pause machine
   submissions and browser build operations until routes and pods agree.
2. Sync [ee-ops #3347](https://github.com/PingCAP-QE/ee-ops/pull/3347).
   Verify registry convergence on both replicas, the closed NetworkPolicy
   on 8081, accepted HTTPRoutes and SecurityPolicies, and the signed listener.
   Check that `eg-internal` is the only ingress to the isolated port.
3. Before merging the CI change, verify the live `ee-cd/tibuild` EventListener
   and its running pods have converged on all five exclusive selectors and
   the scenario overlay. The new triggers depend on this listener.
   Sync [ci #5765](https://github.com/PingCAP-QE/ci/pull/5765) and verify
   the listener selects `type=tibuild-refresh` after HMAC verification.
   Deploy TiBuild from ee-apps #1208 with `-gateway-build-addr=:8081`,
   verify the Ent scenario migration, then deploy Portal. Hold the new
   TiBuild image until triggers are ready because internal callers can
   submit immediately. Resume clients after testing the existing scenarios.
4. Test granted and denied identities on all four operations in staging.
   Check wrong-scenario IDs, non-owner reruns, invalid Bearer plus valid
   cookies, duplicate cookies, foreign Origin, direct browser tokens and
   unlisted Kubernetes accounts. Verify legacy clients and watch 403/503
   rates. Only then sync reviewed Refresh grants and verify an authorized
   branch build reaches the official pipeline. A listener 202 can still
   mean a branch was filtered by Tekton.
5. To roll back, pause submissions including cluster workloads, revoke
   Refresh tuples and drain in-flight work. Restore Portal, TiBuild and
   the previous Gateway routes and registry together. Restore Trigger-level
   checks before rolling back the EventListener. Restore the prior model
   pin last, after removing tuples that require the new relation. Verify prior grants and resume traffic.
   Keep build records. Revoking Gateway grants alone cannot stop K8s callers.

## Machine requests

TiBuild also has a `machine-access.yaml` route on the **same URL** with an
additional `Authorization: Bearer ...` header match on the scenario prefix.
The legacy create POST has a separate exact machine match. Gateway API header match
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

Follow the grant migration and deployment sequence above. Verify both
authzd replicas before opening traffic. An authorization transport failure
returns 503. A denied grant must prevent forwarding on reads and writes.
Do not trigger real builds or publishing operations as production security probes.
After an authorized rollout, check all affected SecurityPolicies are Accepted,
verify the live Envoy configuration selects the required-JWT routes ahead of the
browser fallback, and repeat safe browser/login/read smoke checks. A manifest or
local filter test is not proof of live enforcement or completed rescanning.
Track Helix finding `95054e85-c1c8-4827-acff-cc1f5ee1538f` through deployment and
rescan separately; the Publisher part of that finding is closed by removing the
route instead of hardening it, and authentication/identity authorization remains
a separate finding.
