# EE Portal

See the [operations handoff](../../../docs/ee-portal-operations.md) for owners, the traffic report and recovery.

The 1.x chart serves a static React bundle under `/web`. The route accepts
GET and HEAD only on `https://prow.pingcap.net/web`. The gateway verifies
the Google ID token and requires the exact hosted domain `hd=pingcap.com`.
All members of this Workspace are eligible, with no individual overrides.
The browser shares a session across Portal, TiBuild, Delivery Approval,
the GSA catalog and the GSA and GitHub management APIs. The session grants
no business permissions. Keep the backend checks, including OpenFGA on
DevBuild creation and the pilot restrictions on broker diagnostics.

The route, policy and dedicated OAuth Secret live in `apps`, which already
has access to the EE Apps OAuth client. The named Service grant permits
HTTPRoutes from `apps` to reference the static Service. No credentials are
mounted on the Portal pods. Keep the grant scoped to this Service.

Check the Helm test and both replicas before exposing the route. Verify the
ExternalSecret is Ready, the policy and route are Accepted and the route has
ResolvedRefs. An anonymous request must redirect to Google. Check a deep link
in a signed-in browser. Inspect the static entry point locally with

```sh
kubectl -n ee-portal port-forward service/ee-portal 18080:8080
curl -fsSI http://127.0.0.1:18080/web/tibuild/123
```

Browser API traffic uses the respective service routes on the same host.
Port-forwarding serves static files only. Do not add the Portal namespace
to the TiBuild ingress policy. No backend authorization, database or
service-account credentials are required for static content.

Publish `https://prow.pingcap.net/web/tibuild` directly to Workspace users.
The retired `/tibuild/web` entry returns HTTP 404.
Review any change to the Workspace rule together with the matching route guard.

## Delivery links

Opening **Request customer download** for a TiBuild binary goes to
`/web/delivery/new`. TiBuild adds `repository`, `tag` and `file` from
the OCI artifact when serving the build report, including older builds.
Review the prefilled file before submitting. The link grants no access.

Approval cards use `/web/delivery/requests/<id>`. The service under
`/dl/grants/api/v1` authorizes every action. Old approval pages under `/dl/grants`
are retired. Open My requests or Pending in Portal for historical details.

After changing `delivery_approval_url` in `tibuild/v2/external-secret-config.yaml`,
verify the `v2-config` ExternalSecret, configuration reload on both API
replicas and a successful build's single-file link. Keep the Portal URL
when rolling back TiBuild. The former `/dl/grants` form is unavailable.

## Browser session checks

Run `python3 scripts/check_gcp_oidc_sessions.py` from the repository root.
CI verifies the rendered policy identities, route hosts, OAuth client
sources, callbacks, logout paths and complete cookie settings. It never
needs Secret data. The live contract is `gsa`.

The test fixtures also cover independent login, a Portal-only suffix and a
withdrawal with distinct new suffixes. Activating any of them requires
a reviewed change to the active stage, the corresponding manifests and
the existing upgrade and Portal guards.

The shared policies use one host-only session on
`prow.pingcap.net`. Keep CI Dashboard and `/dl` independent. Preserve
each service's authorization checks and the separate machine routes. Before
sharing, verify how Envoy handles request cookies and upstream Set-Cookie
headers on same-origin routes, including routes outside the session group.

GKE routes `/jenkins` directly to Jenkins, which handles OIDC in the
application. Leave that path unchanged and outside the Envoy rollout and
its acceptance criteria. Browsers can still send same-host cookies with
`Path=/` to that path.

For withdrawal, choose a fresh name for each policy. The recovery names
in the fixtures are examples for one transition only. Never restore the
previous names while sessions or refresh credentials could still be valid.
A name change does not revoke a token. Keep the upgraded gateway running
while verifying logout, account changes and the absence of write replay.
