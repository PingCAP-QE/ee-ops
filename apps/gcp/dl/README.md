# Internal authenticated downloads

The `dl` release serves existing OIDC-protected `/dl` routes. Its Kubernetes
identity `dl/dl` maps to `hotfix-binaries-reader`; the separate `dl-public` and
`dl-management` releases keep `tidbx-gar-reader`.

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
