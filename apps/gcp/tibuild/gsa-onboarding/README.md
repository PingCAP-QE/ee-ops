# GSA onboarding worker in the existing tibuild namespace

This runs the worker from [ee-apps#1097](https://github.com/PingCAP-QE/ee-apps/pull/1097)
on the existing GCP `prow` cluster in `tibuild`. It adds no namespace,
NetworkPolicy, node pool, cloud IAM grant, public endpoint or candidate-build
pipeline. The worker manages collaborator access and optionally serves the internal source
credential endpoint; it does not execute builds,
product tests, test gates or public promotion.

## Activation

The GitOps state runs **one replica**, pinned to the multi-platform digest from
`ee-apps` merge `ae74a870e1e163cc0e09ff31094d07b535286b30` (release tag
`v2026.12.13-4-gae74a870`). All three distinct credentials were checked before
activation: management is `ti-chi-bot` with `repo`, invitations are
`ti-security-bot` with `repo:invite`, and source is `ti-security-bot` with `repo`.
The invitation-list endpoint returned 200. Actual invitation acceptance is
validated by a no-vulnerability canary, not inferred from that read-only check.
Operator configuration was initialized with no registrations; no real advisory
is enrolled by this GitOps change.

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
and rotation before adding an approved registration. An empty registration
list makes no grants; starting the process alone does not prove access is ready.

## Persistence and upgrades

Use exactly one replica, Recreate upgrades, and the same RWO POSIX PVC. The
worker creates a private `0700` ledger directory under the volume mount, uses
`0600` files, fsync and an exclusive writer lock. The pod runs as UID/GID 65532
with `fsGroupChangePolicy: OnRootMismatch`, without an API token or role binding.
Do not run an init container that recursively changes the ledger permissions.

The existing `standard-rwo` class uses Delete reclaim policy. Flux pruning of
this PVC is explicitly disabled, but manually deleting the PVC can still delete
the disk. Back up/restore the ledger with its operator configuration and original
file ownership. Never replace it with an empty volume for existing grants
without reconciling ownership and revocation history.

## Activate and verify

1. Confirm the immutable published image and ExternalSecret readiness. Store
   approved configuration in Secret Manager; the initial list is empty.
2. Watch the one-replica rollout,
   mount permissions, process restarts and generic reconciliation errors. The
   worker has no HTTP readiness endpoint; Pod Ready alone is not an access verdict.
3. Validate a no-vulnerability canary with the restricted ledger and the actual
   three identities. Confirm `access_ready`, fresh `verified_at` and no reason.
   Validate restart/ledger persistence, token rotation and revocation separately.
4. Candidate compilation uses existing `PingCAP-QE/ci` jobs with login-protected
   reads. That integration is separate from this onboarding deployment.

## Internal credential delegation

The new credential listener and caller policy are described in
[the GSA runtime contract](../../../../docs/gsa-build-runtime.md). This service
is reachable only by its cluster Service, with internal TLS and two independent
TokenReviews (relay identity and original workload identity). Source PAT storage
and advisory registrations remain here; no PAT Secret is projected into CI or
the general token broker. Update the pinned image to the delegation release
before merging the listener changes; the prior onboarding image has no API.
