# GSA onboarding worker in the existing tibuild namespace

This runs the GSA broker from [ee-apps#1180](https://github.com/PingCAP-QE/ee-apps/pull/1180)
on the existing GCP `prow` cluster in `tibuild`. It adds no namespace, node pool,
cloud IAM grant or candidate-build pipeline. The only public GSA endpoint
is the authenticated read-only management API. The worker manages
collaborator access and serves the internal source credential endpoint; it does
not execute builds, product tests, test gates or public promotion.

## Activation

The GitOps state runs **one replica**, pinned to the multi-platform digest from
`ee-apps` merge `fe2c8a1c48f9b79f4bcd48d2290e94c3e0c47142` (release tag
`v2026.12.20-22-gfe2c8a1c`, index
`sha256:64d7c007a7e22c2e83a69137cc94a79517fee50df2e98ff44afd0a76fc6367ae`).
GitHub token broker's `gsa.url` points to this internal HTTPS service after the
client/helper upgrade rollout. Its deployment-level `gsa.repositoryPatterns`
route is configured once as `"*/*"`; GSA broker remains the authority for exact
registrations and caller access. Deploy the ee-apps#1117 broker before removing
legacy exact-fork App-policy grants. App-covered repositories retain App policy
checks; only a definite installation miss permits GSA delegation. A URL alone
still disables delegation. Before activation, verify deployment health, GSA's
relay/caller policy and the protected credential path in the runtime contract. Clearing `gsa.url` restores the
original App-only behavior; it does not revoke collaborator access or delete
the existing ledger. Changing this URL does not submit a product build.
The three distinct credential roles remain: management is `ti-chi-bot` with `repo`, invitations are
`ti-security-bot` with `repo:invite`, and source is `ti-security-bot` with `repo`.
Validate actual invitation acceptance with a no-vulnerability canary; an
invitation-list response alone does not prove acceptance. Operator registration
configuration is held outside this public repository. This GitOps change does
not add or alter registrations.

| GCP Secret Manager key | Mounted Kubernetes Secret/key |
| --- | --- |
| `gsa__onboarding__config` | `gsa-onboarding-config/config.json` |
| `gsa__onboarding__management_pat` | `gsa-management/token` |
| `gsa__onboarding__invitation_pat` | `gsa-invitations/token` |
| `github__ti_security_bot__pat` | `gsa-source/token` |

The existing `ClusterSecretStore/ee-gcp-sm` and its namespace allowlist are
unchanged. This follows the current shared secret-management trust boundary;
it does not create per-advisory or cross-workload isolation. Restrict ordinary
operator access to sensitive credentials and never put token values or real
advisory registrations into this public repository.

The worker checks that management, invitation and source token values are
**different**. The existing source PAT cannot be reused in the invitation slot.
The management credential must match the configured management user ID, and
both bot credentials must match the configured bot ID. Verify real API scopes
and rotation before adding an approved registration. The worker is idle when
both manual registrations and discovery policies are empty and no cleanup is due.

## Optional discovery

This image upgrade leaves the private configuration unchanged. With no
`discovery` policies, manual registrations keep their fixed deadlines and the
worker retains the existing ledger format. An empty manual list alone does
not disable automatic grants when discovery is configured.

Before enabling an upstream, verify the management user can list its draft
advisories and read private-fork PRs before the source bot joins. Back up the
ledger and record the matching operator configuration version. The first
discovery scan upgrades the ledger to v2. After that, use a v2-capable image
for recovery. Removing a policy retires its managed grants and requires the
worker to finish cleanup. It does not downgrade the ledger. See the
[discovery and recovery guide](https://github.com/PingCAP-QE/ee-apps/blob/fe2c8a1c48f9b79f4bcd48d2290e94c3e0c47142/gsa-broker/docs/discovery-lifecycle.md).

## Persistence and upgrades

Use exactly one replica, Recreate upgrades, and the same RWO POSIX PVC. The
worker creates a private `0700` ledger directory under the volume mount, uses
`0600` files, fsync and an exclusive writer lock. The pod runs as UID/GID 65532
with `fsGroupChangePolicy: OnRootMismatch`. Automatic token mounting stays off;
the credential API explicitly projects its Kubernetes identity and receives only
`create tokenreviews` RBAC for validating relay and caller proofs.
Do not run an init container that recursively changes the ledger permissions.

The existing `standard-rwo` class uses Delete reclaim policy. Flux pruning of
this PVC is explicitly disabled, but manually deleting the PVC can still delete
the disk. Back up/restore the ledger with its operator configuration and original
file ownership. Never replace it with an empty volume for existing grants
without reconciling ownership and revocation history.

## Activate and verify

1. Confirm the immutable published image, certificate and ExternalSecret
   readiness. Keep approved registrations in Secret Manager; preserve existing
   configuration and ledger during the upgrade.
2. Watch the one-replica rollout,
   mount permissions, process restarts and generic reconciliation errors. The
   HTTPS `/healthz` probe reports listener availability only. Pod Ready is not
   a registration or source-access verdict; a healthy listener must still reject
   unready, expired or revoked registrations.
3. Validate a no-vulnerability canary with the restricted ledger and the actual
   three identities. Confirm `access_ready`, `verified_at` no older than three
   minutes, an empty reason and a source credential fingerprint matching the
   controller-validated token. Rotation and legacy ledgers require a new
   successful reconciliation before credential issuance.
   Validate restart/ledger persistence, token rotation and revocation separately.
4. Candidate compilation uses existing `PingCAP-QE/ci` jobs with login-protected
   reads. That integration is separate from this onboarding deployment.

## Internal credential delegation

The new credential listener and caller policy are described in
[the GSA runtime contract](../../../../docs/gsa-build-runtime.md). This service
is reachable only by its cluster Service, with internal TLS and two independent
TokenReviews (relay identity and original workload identity). Source PAT storage
and advisory registrations remain here; no PAT Secret is projected into CI or
the general token broker. The Deployment already pins the published delegation
release above; verify that exact digest during rollout. Upgrade HTTP client
consumers and the helper before enabling the GSA URL.

`/healthz` deliberately stays independent of individual registration state.
An empty registration set is a valid idle service, and one expired or revoked
advisory must not remove the endpoint for other registered repositories. The
credential endpoint itself checks fresh access-ready state, current token
fingerprint and live GitHub access on every request; it releases no credential
when any check fails. Validate those protected requests and the restricted
ledger before activation rather than treating Pod Ready as authorization.

## Read-only pilot

Provision the immutable `tibuild/gsa-read-pilot` Secret out of band before
the rollout. `reader` must be the approved lowercase Workspace email and
`upstream` the decimal repository ID approved for this pilot. Restore both
from the restricted approval record during disaster recovery. Never infer
the scope from the whole discovery list. To rotate, prepare a new versioned
Secret, review the references and roll the single writer. Do not place
these values in Git. Only the public client ID is needed from the OIDC
Secret. The controller independently verifies the forwarded Google token.

The browser uses `GET /gsa-broker/api/v1/*` on `prow.pingcap.net`. It joins
the Portal session through the existing `/web/oauth2/callback` and `/web/logout`.
The gateway validates the Google client and hosted domain. The independent
service check restricts access to the approved reader and upstream. Keep the
same GET prefix on the duplicate-cookie rejection route. Cookies, user headers
and Authorization never reach the service. Do not expose credential paths.

Check the management certificate, its ca.crt and NetworkPolicy first.
Verify 9443 from the gateway and deny direct connections from untrusted
pods. Port 8443 retains its TokenReview boundary. A management snapshot
is historical and cannot mint credentials or change discovery.
Withdraw the browser route first, then remove management options and the
dedicated mount. Keep the same RWO ledger and v2-compatible image.

## Advisory fork catalog

Envoy rewrites `GET /gsa/api/v1/upstreams/{upstream}/advisory-forks` to the broker API
`/v1/upstreams/{upstream}/advisory-forks` on the dedicated TLS port. Envoy handles
Workspace login using the shared Portal session. The Portal route owns its
OAuth callback and serves the frontend. Authzd resolves the
`owner~repository` path key against
`apps/gcp/authzd/gsa-advisory-fork-resources.json` and checks `read` on its
OpenFGA capability. The network policy admits only Gateway pods to the
directory port. Envoy verifies the directory listener using the CA in the
existing `gsa-credential-tls` certificate Secret.

1. Merge the ee-apps API change and wait for the Broker image to publish.
   Review the Gateway route and its production authzd rule together in
   ee-ops.
2. Reconcile the authzd workload, Gateway routes, TLS and network policy.
   After the cookie guard and network policy are in place, pin the new Broker
   digest, set `GSA_CATALOG_LISTEN=:8444`, expose the named `catalog` pod port,
   and verify all three listeners. Keep the current Portal image during
   this step.
3. Grant `caller` on the mapped capability, such as
   `capability:gsa.advisory-forks.read/pingcap/tidb`, to the approved principal
   or team through the existing OpenFGA grant process. Use one grant per
   upstream. Verify a granted user sees only the intended canary fork and
   open PRs, and that a user without that upstream grant gets 403. Check that
   the separate Broker credential endpoint remains reachable via the
   GitHub token broker and that a pod outside Envoy cannot connect to port
   8444.
4. Dispatch the ee-apps EE Portal workflow with the currently deployed
   digest and `delivery_shared=true`. Promote its stage image first, wait
   for all replicas and the Helm test, then promote the switch image.
5. After Portal promotion, submit an ordinary DevBuild from an approved
   branch or PR and check the ordinary list, detail and pipeline. Submit a
   GSA DevBuild using an authorized canary fork and PR and check the GSA list,
   detail and pipeline.
