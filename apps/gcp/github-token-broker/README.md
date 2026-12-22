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
