# GCP policy diagnostics

Keep the ingress restrictions in management-boundary.yaml in place before enabling
either listener. Provision an immutable github-policy-proof Secret (key proof,
at least 48 random bytes encoded as base64url) in this namespace. Share it only
between the readers and diagnostics. Never reuse a signing or login key. Rotate
with a versioned Secret and coordinated rollout of both consumers. A mismatch
temporarily disables diagnostics. No App credentials or SA tokens belong in the
diagnostics Deployment. Keep its image digest paired with the release tag and
EXPECTED_REPLICAS aligned with the issuer count.

For rollback detach the browser route and remove its grants first. Revert the
diagnostics Deployment, Service, TLS policy and release together. Check both
issuer replicas, Helm tests and the original machine route before retiring the
proof or network restrictions. No policy or credential changes are required.

### Browser access

The apps/github-policy HTTPRoute shares the Portal OIDC session. Its SecurityPolicy
calls authzd in browser mode. The registry enforces github.policy.read on all
four endpoints and additionally github.policy.simulate for POST /simulations.
Manage access through OpenFGA only. A caller on capability:github.policy.read
may inspect every loaded GCP grant. Never add these tuples for a whole domain
or group as part of the pilot. Simulation does not issue credentials.

Remove simulation access before read access. Withdraw the route, security
policy, reference grant and registry entries together before removing workers.
The duplicate cookie rules must remain until the management route is gone.
