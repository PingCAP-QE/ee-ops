# GSA onboarding worker in the existing tibuild namespace

This runs the GSA broker from [ee-apps#1118](https://github.com/PingCAP-QE/ee-apps/pull/1118)
on the existing GCP `prow` cluster in `tibuild`. It adds no namespace, node pool,
cloud IAM grant, public endpoint or candidate-build pipeline. The worker manages
collaborator access and serves the internal source credential endpoint; it does
not execute builds, product tests, test gates or public promotion.

## Activation

The GitOps state runs **one replica**, pinned to the multi-platform digest from
`ee-apps` merge `da0998b235413ca7229db81fc128727bed534f23` (release tag
`v2026.12.13-23-gda0998b2`, index
`sha256:15544e442653b16e2df57d6ce62dd8a9bf9946b5b1a771a880c8030cce5a9664`).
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
[discovery and recovery guide](https://github.com/PingCAP-QE/ee-apps/blob/da0998b235413ca7229db81fc128727bed534f23/gsa-broker/docs/discovery-lifecycle.md).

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

## EE Portal build-source directory

The exact `GET /web/api/gsa/build-sources` route uses the existing Portal
Google session. Envoy sends the signed Portal ID token over verified backend
TLS. The broker independently validates it and authorizes the Google
subject for each explicitly granted upstream.

1. Publish the GSA broker image from ee-apps, then pin its digest in this
   deployment and wait for Flux to reconcile the broker, Gateway route and
   backend TLS policy. Leave the directory closed while the image changes.
2. Once the new broker is running, set `catalog_readers` in the existing
   private `gsa__onboarding__config` JSON. Map each approved Google subject
   to its exact upstream repository names and keep the existing
   registration and discovery settings. The previous broker rejects
   configuration containing the new field.
3. After the secret refresh, verify the directory returns a ready fork
   and open PR for an approved Portal user and returns 403 for a
   signed-in user without a reader grant.
4. Dispatch the ee-apps EE Portal workflow with the currently deployed
   digest and `delivery_shared=true`. Promote its stage image first, wait
   for all replicas and the Helm test, then promote the switch image.
5. After Portal promotion, submit a normal DevBuild from an approved
   branch or PR and confirm it opens in the ordinary list and detail.
   Submit a GSA DevBuild from an authorized canary fork and PR, then confirm
   its detail and pipeline status are reachable from the GSA list.

Remove `catalog_readers` and wait for the secret refresh before rolling
the broker back to an image that predates the directory.
