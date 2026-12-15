# GSA build runtime preparation

Reuse the existing GCP `prow` cluster and `ee-cd`/`tibuild` namespaces. Runtime
configuration maps scenes to GAR; GitHub credentials use the existing token
broker as the single client entry point.

- No source PAT Secret is created in `ee-cd` or in GitHub token broker. The
  existing source credential stays mounted only in GSA broker's trusted context.
- `gsa-checkout` has no automatic ServiceAccount token and no GitHub/registry
  credentials. The checkout Task projects a 10-minute Kubernetes identity only
  into its clone step, to authenticate to GitHub token broker.
- GitHub token broker first uses its existing App installation lookup. Only
  `ErrNoInstallation` reaches the configured GSA broker URL; an empty URL
  immediately preserves the original not-found behavior. Other GitHub errors,
  policy denials and token-mint failures are not delegated.
- GSA broker serves an internal TLS endpoint, independently TokenReviews relay
  and original caller proofs, and checks its registration/ledger plus live
  GitHub identity, advisory and fork access. It returns only the source PAT;
  management and invitation credentials never leave the service.
- GSA credentials are identified as `source=gsa`, carry no fake token expiry,
  and are not cached by either broker or the updated git helper. The helper
  capability check rejects old images before requesting a credential. Its
  release pin in CI must be updated after ee-apps publishes the new image.
- `tibuild-build-scenarios` is the sole dev/hotfix/gsa-to-GAR mapping. Triggers
  receive it through Flux substitution and the Pipeline mounts the same map.
  Tibuild and source plans carry no registry overrides.

The internal certificate uses the existing `internal-ca`; GitHub token broker
mounts the existing `github-token-broker-ca` trust bundle. TokenReview permission
is limited to the GSA service identity. This adds no dedicated namespace or
candidate-code isolation boundary. Source PAT permissions/lifetime remain those
of the original bot token; request approval is not GitHub token narrowing.

## Rollout prerequisites

This is the preparation rollout: `gsa.url` stays empty, so the updated token
broker keeps its original App-only behavior. Both broker images are pinned to the published ee-apps#1101 release
`v2026.12.13-9-g78724cc7`; chart `0.2.5` is published. The new GSA API can reconcile
and be validated while client consumers are upgraded separately. Enable the
URL only in a follow-up after those client rollouts are observed healthy.

Before activation, add the following read-only caller rule to the existing
private `github-token-broker-policy` GCP Secret, preserving all other grants:

```yaml
- caller:
    namespace: ee-cd
    service_account: gsa-checkout
  allow:
    - owner: pingcap
      repositories: ["*"]
      max_permissions:
        contents: read
```

This is entry authorization, not an advisory registration. GSA broker remains
responsible for exact registered repository IDs, expiry and access. Its separate
caller policy allows only `ee-cd/gsa-checkout`, and trusts only the
`github-token-broker/github-token-broker` relay identity.

Deploy GSA TLS/API/RBAC and verify access denials. A legacy ledger must complete
a successful reconciliation to bind readiness to the current source-token
fingerprint; token rotation must also pass that check before issuance resumes.
Keep the credential listener reconciliation interval at most one minute.
The Deployment's `/healthz` readiness probe checks listener availability only;
it does not prove a registration is eligible for credentials. Validate the
restricted ledger and protected credential requests before activation. An idle
service or an expired registration must not take the shared endpoint away from
other callers; request-level readiness and fingerprint checks remain mandatory.

The release dependency fix is tracked in
[ee-apps#1103](https://github.com/PingCAP-QE/ee-apps/pull/1103), which rebuilds
consumer images when the shared client changes. Before enabling the token broker GSA URL, deploy the updated HTTP client
consumers (including tibuild and chatops) as well as the new helper. Older HTTP
clients can cache a GSA PAT and do not honor the terminal `gsa_unavailable` error
marker. Their new image pins are an activation prerequisite, in addition to
the two broker images and helper release. Then enable the updated token
broker with its GSA URL and CA. Deploy the updated CI helper/checkout and source
plan contract next. Recheck private GAR IAM and authenticated dashboard/API/log
reads before submitting a fresh fixed-SHA canary. Resource creation does not
trigger a build. The common tibuild GSA create/rerun API remains disabled.
