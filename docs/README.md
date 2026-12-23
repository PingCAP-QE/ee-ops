# Documentation Index

This directory contains repository design notes, migration guides, and operational runbooks.

## Documents

- [EE Portal operations](ee-portal-operations.md) covers supported links, traffic checks, incident response and rollback.
- `kyverno-policy-testing.md`: how to keep Kyverno policies reliable through review, rendered-manifest checks, execution tests, and regression coverage
- `TEKTON_MIGRATION.md`: notes related to Tekton migration work
- `gar-controlled-delivery/README.md`: controlled private-delivery design and related implementation documents
- `github-actions-secrets/README.md`: GitHub Actions secrets central management design
- `git-cdn-jenkins-auth.md`: Jenkins Git CDN URL rewriting and public/private repository authentication
- `github-token-broker-external.md`: the retired public JWT entry for the GitHub token broker — why it was removed and how to restore it
- `zot-personal-namespaces.md`: `personal/**` namespaces on `cr.pingcap.net` (tencentcloud zot): Workspace permissions, namespace ownership and troubleshooting
- `zot-ttl-namespaces.md`: `ttl-*` scratch namespaces on `cr.pingcap.net`: the ttl.sh-style shared-write design, the employee-only OIDC principal set, and why tags are immutable (`read` + `create`, no `update`)
- `external-secrets-scope.md`: generated inventory of the namespaces and GCP secrets reachable through `ClusterSecretStore/ee-gcp-sm`, plus the trust-domain split planned to narrow it
- `gcp-gateway-backend-tls.md`: authenticated GKE-to-Envoy TLS, caller audit, staged rollout and runtime acceptance gates

- `gcp-network-policy-enablement.md`: GKE NetworkPolicy rollout record, permanent rules, runtime checks and recovery

## Notes

Many documents in this repository are design-oriented and scoped to a specific subsystem.

For Kyverno policy work, prefer reading `kyverno-policy-testing.md` before changing rules or tests so quality checks remain consistent across review, local verification, and CI.
