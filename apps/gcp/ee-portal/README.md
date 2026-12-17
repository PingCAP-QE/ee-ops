# EE Portal

The 1.x chart serves a static React bundle under `/web`. This first deployment
has no HTTPRoute. Confirm the Helm test and both replicas before enabling the
pilot. Inspect the static entry point with:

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
