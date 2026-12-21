# EE Portal

The 1.x chart serves a static React bundle under `/web`. The pilot accepts
GET and HEAD only on `https://prow.pingcap.net/web`. Google login and the
verified Workspace email allowlist are enforced at the gateway. Adding a
pilot user requires a policy review and matching regression test changes.
Envoy Gateway 1.10.1 still scopes HMAC and expiry cookies to each policy by default.
Use independent sessions and sign-out actions. The Portal opens the existing
TiBuild browser entry in a separate tab if its session needs renewal.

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

Browser API traffic uses the existing TiBuild route on the same host.
Port-forwarding does not provide this API. Do not add the Portal namespace
to the TiBuild ingress policy. No backend authorization, database or
service-account credentials are required for static content.

The experimental `modules/` and `generated/` directories remain only for
legacy compiler checks. No registry is projected. Do not restore `/ee`
or its proxy. A rollback withdraws the Portal route first, then reverts the
image pin. Keep the existing `/tibuild/web` available throughout the pilot.

## Browser session checks

Run `python3 scripts/check_gcp_oidc_sessions.py` from the repository root.
CI verifies the rendered policy identities, route hosts, OAuth client
sources, callbacks, logout paths and complete cookie settings. It never
needs Secret data. The live contract is `independent`.

The test fixtures also cover a Portal-only suffix, shared login and a
withdrawal with distinct new suffixes. Activating any of them requires
a reviewed change to the active stage, the corresponding manifests and
the existing upgrade and Portal guards.

Only the Portal and TiBuild browser policies are candidates for shared
login. Keep CI Dashboard and delivery approval sessions independent. Preserve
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
