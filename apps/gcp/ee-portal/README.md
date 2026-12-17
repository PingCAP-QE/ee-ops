# EE Portal

The 1.x chart serves a static React bundle under `/web`. Preflight permits
only the exact Google callback and HEAD on `https://prow.pingcap.net/web`. Google login and the
verified Workspace email allowlist are enforced at the gateway. Adding a
pilot user requires a policy review and matching regression test changes.
Envoy Gateway 1.9 assigns HMAC and expiry cookies per policy UID.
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
