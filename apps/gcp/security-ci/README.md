# GSA runtime on the existing GCP prow cluster

Target: `pingcap-testing-account / us-central1-c / prow`. Both namespaces are
long-lived. No separate cluster or security GAR repository is planned.

This is an **inactive foundation**. The parent `apps/gcp/kustomization.yaml`
does not reference this directory. Even when rendered independently, the
onboarding Deployment has zero replicas and the candidate namespace has a
zero-Pod quota. No Task, Pipeline, EventListener, Service, public route, cloud
IAM grant or release identity is included.

| Namespace | Contents | Credentials and access |
| --- | --- | --- |
| `security-ci-control` | Trusted onboarding worker, private RWO ledger, explicit DNS/GitHub API egress | Separate management, invitation and source Secret mounts; operator registration in a fourth Secret; no Kubernetes token or GCP identity |
| `security-ci` | Reserved candidate execution namespace, default-deny ingress/egress, zero-Pod hold | Unprivileged `security-build` ServiceAccount without credentials, role bindings or cloud IAM |

The trusted worker is [ee-apps#1097](https://github.com/PingCAP-QE/ee-apps/pull/1097).
It only reconciles collaborator access. `access_ready` does not authorize
candidate execution. All three credential clients currently share one trusted
process; the mounts do not provide process isolation.

## Activation gates

1. Complete the [shared-cluster network change review](../../../../docs/gsa-prow-network-policy-rollout.md).
   Confirm enforcement on every eligible node and run positive and negative
   probes. Applying NetworkPolicy objects alone does not enforce them.
2. Audit existing namespace/cluster RoleBindings and Cloud Logging/project IAM
   readers. Provide restricted routing/storage and restricted readers for
   candidate logs, artifacts and source. Namespace isolation does not override
   broad cluster or project permissions. Do not run private candidates until
   those real access checks pass. Cluster/node administrators remain trusted.
3. Merge and publish the reviewed worker, then replace `:unreleased` with its
   immutable image digest. Use only one worker replica, Recreate upgrades and
   the same POSIX ledger; validate file-lock, private-directory mode and fsync
   on a real PVC, including restart. `gsa-ledger-retain` deliberately retains
   the disk after PVC deletion: recovery/rebind must preserve the original
   ledger and UID/GID, never silently start a new ledger for existing grants.
4. Provision scoped, independently rotatable credentials. The planned GCP
   Secret Manager mappings are:

   | Remote key | Local Secret/key | State |
   | --- | --- | --- |
   | `gsa__onboarding__config` | `gsa-onboarding-config/config.json` | To provision by approved operators |
   | `gsa__onboarding__management_pat` | `gsa-management/token` | To provision with advisory-management rights |
   | `gsa__onboarding__invitation_pat` | `gsa-invitations/token` | To provision and verify actual invitation scope |
   | `github__ti_security_bot__pat` | `gsa-source/token` | Existing canary source PAT; expiry/rotation still required |

   `control/config.example.json` contains an empty registration list and is
   intentionally not rendered into a Kubernetes Secret. Store actual approved
   registrations in the restricted remote key; do not put GHSA identifiers,
   private repository names or tokens into this GitOps repository. Restrict
   management of these remote keys. The dedicated namespaced `gsa-sm` store
   uses `gsa-secret-sync`, not the broad shared `ee-gcp-sm` store. Provision
   its GCP service account with Secret Accessor on exactly the four named
   secrets and Workload Identity User only for
   `pingcap-testing-account.svc.id.goog[security-ci-control/gsa-secret-sync]`.
   Do not mount this sync identity into worker or candidate Pods.

   **Inherited access must also be closed first.** The existing project's
   unconditional Secret Accessor grants include `external-secrets-sa` and
   `gcp-sm-github-actions`. A dedicated SecretStore cannot deny those identities
   access to secrets in the same project. Review their real consumers, replace
   broad grants with scoped/conditional access excluding all GSA keys (including
   the existing source PAT), and verify denied reads from ordinary CI identities.
   Audit other inherited/custom roles and shared-store credentials too. Do not
   upload long-term management/invitation credentials before this is resolved.
   No secret values or cloud IAM changes are created by these manifests.
5. Review a follow-up activation diff adding this directory to the parent
   Kustomization and setting worker replicas to **1**. Keep the execution
   namespace at zero Pods. Confirm empty registrations first, then use only
   the approved no-vulnerability canary to validate identity/scope checks,
   invitation matching, rotation, restart, revocation and lost responses.
6. Candidate execution requires a separate change: trusted fixed-SHA bundles,
   gated trigger templates, role-specific GCS source/verify/release IAM,
   restricted logs and audited dependency egress. Only then replace the
   zero-Pod hold for isolation probes and, after their acceptance, candidate
   jobs. Never copy worker Secrets into the execution namespace. No TiUP
   access is permitted; final release uses the existing hotfix locations.

There are no worker HTTP endpoints or health probes in this iteration. A
running Pod does not prove reconciliation succeeded. Use the restricted ledger
and canary acceptance report; standard logs contain only generic error codes.
Do not dump the ledger into shared logging or CI artifacts. Mounted Secrets
are whole-volume mounts (no `subPath`) so the process can reload rotations.

## Local validation

```bash
kustomize build apps/gcp/security-ci > /tmp/gsa-runtime.yaml
kubeconform -strict -ignore-missing-schemas /tmp/gsa-runtime.yaml
```

Validate the repository with `scripts/validate_k8s_yaml.sh` from the `apps/`,
`infrastructure/` and `clusters/` directories, as required by CI. No resources
in this directory are live until an explicit activation change is merged.

References: [External Secrets GKE Workload Identity](https://external-secrets.io/latest/provider/google-secrets-manager/),
[Kubernetes Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/).
