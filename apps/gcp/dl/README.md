# Internal authenticated downloads

The `dl` release serves existing OIDC-protected `/dl` routes. Its Kubernetes
identity `dl/dl` maps to `hotfix-binaries-reader`; the separate `dl-public` and
`dl-management` releases migrate to the separate `dl-delivery-reader` identity
for customer delivery. CI keeps `tidbx-gar-reader`.

## GSA download rollout

- ee-apps#1114 is merged and published dl image
  `v2026.12.13-19-g35a51fe0`. This rollout upgrades only the internal
  `app/release.yaml` image.
- Apply the reviewed ee-infra#234 repository-level internal download reader grants via
  the existing controller, after the follow-up that restores SA metadata has
  cleared the controller apply error. These cover the eight selected
  build-artifact GAR repositories using the
  existing `hotfix-binaries-reader` account. Its historical account ID and
  metadata stay unchanged. Do not run a local apply or grant the public delivery
  identities, general QA/cache readers or anonymous access.
- Add `artifact_registry_adc: true` to the existing `oci.yaml` value in GCP
  Secret `gcp_dl_config_json`, preserving every other key and existing static
  registry credential. `dl-config` is its existing ExternalSecret projection.
  Never print or commit the credential values. This option defaults to false.
- Confirm the mounted configuration, Ready Pod image and Workload Identity.
  Fetch a private candidate checksum and archive through internal dl, verify
  the archive hash, then exercise the real browser login/download route.
- Check existing ordinary downloads and anonymous rejection. Actual browser
  success is required; a port-forward probe only verifies the service backend.

ADC applies to Docker GAR hosts only; other registries keep their static
credentials. It authenticates with the runtime identity and never falls back
when token acquisition fails. Its IAM reach is repository-scoped.

The `/dl/grants` application is an external delivery capability workflow with
independent approval and messaging. P0 internal GSA downloads do not require a
public delivery grant. Do not submit private candidates for external delivery
as part of this rollout.

Rollback: remove only `artifact_registry_adc` from the existing OCI secret
while preserving all other values, and revert the internal dl image change if
needed. Removing the security reader stops internal private downloads; it does
not remove source registrations or published artifacts. No build is submitted
by any rollout step.

## GSA customer delivery (staged follow-up)

This is a separate stage from the completed internal download rollout. The
approval UI accepts the existing repository/tag/file format, and GSA tags already
match the live Linux tag rule. No new approval API, build parameter, namespace or
Kubernetes ServiceAccount is introduced.

| Consumer | Google identity | GAR repositories |
| --- | --- | --- |
| Employees (`dl/dl`) | `hotfix-binaries-reader` | Existing eight build repositories |
| Customer management/public (`dl/dl-management`, `dl/dl-public`) | `dl-delivery-reader` | `hub`, `hotfix`, `tidbx`, `security` |
| CI (`prow-test-pods/tidbx-puller`) | `tidbx-gar-reader` | Existing `tidbx`; no `security` |

Do not add security access to the old shared `tidbx-gar-reader`. Live inspection
found that its only Workload Identity member is the CI KSA; the two delivery KSA
annotations alone do not establish an impersonation grant. The infra follow-up
must bootstrap/import the customer identity and exactly those two WI members,
then apply four repository-level reader grants. Its identity has no GCS role,
key or project-wide reader permission. Keep that PR draft until the administrator
bootstrap and a refreshed controller-state plan are reviewed.

Rollout order:

1. Complete the ee-infra#236 customer-delivery identity rollout and verify its
   four repository grants and exactly two WI members. Existing CI/internal
   identity policies must stay unchanged.
2. Merge this runtime change. Both delivery releases use the published
   ADC-capable image `v2026.12.13-19-g35a51fe0` (digest
   `sha256:469b6ac5fb4463c8a6b891ded59b2ead88985123f7cd5e5bf8bd2dbc3d1abaa6`)
   and the new GSA annotation. Existing OCI ConfigMap already opts into ADC.
   Verify Ready Pods, their identity, and ordinary delivery before enabling GSA.
3. Review the read-only policy plan:

   ```bash
   uv run --no-project --with pyyaml python scripts/dl_delivery_policy.py
   ```

   The script adds only the security repository prefix to `delivery-approval` in
   existing GCP Secret `gcp_dl_delivery_policy_json`; other issuers, credential
   hashes, tag rules, TTLs and JSON fields are preserved. It prints no policy or
   capability URL. No new machine credential or Secret is needed.
4. After policy approval, run the same command with `--apply`. It refuses until
   the pinned GCP cluster, both deployment images, complete rollout status,
   workload ServiceAccounts and KSA annotations match this
   review, rechecks the Secret version, then adds one version. Force-sync the
   existing `dl-delivery-policy` ExternalSecret and verify management/public
   application reload. Do not modify a saved Terraform plan or state Secret.
5. Submit one clearly labelled internal GSA canary request with a short TTL.
   This sends cards to the existing approver list. The requester cannot approve
   their own request: a different current approver must review it. Approval
   creates bearer capability links and sends them only to the requester; anyone
   holding such a link can download its pinned file before expiry/revocation.
   Confirm the intended artifact, TTL and link handling before issuing access.
6. Verify approval/rejection and self-approval denial, correct-file download and
   hash, malformed-token rejection, revoke denial and expiry. Do not send the
   canary link to an actual customer. Record the observed results; an accepted
   form alone is not an end-to-end approval pass.

Rollback: remove only the security prefix from the approval issuer, revoke all
GSA shares already created (policy removal alone does not invalidate shares),
then roll back the delivery images/annotations if needed. Keep the narrow new
identity during recovery; reverting to the shared CI identity must never grant
CI access to security. Internal employee downloads are unaffected.
