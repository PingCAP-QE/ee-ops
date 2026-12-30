# Build identity admission

Flux sets the namespace to ee-cd. Run `kyverno test tests/identity`
from the configs directory. Tests use the EventListener, pipelines controller
and an unrelated identity against the same resources.

| Identity | Linux pipeline task | Local Task |
| --- | --- | --- |
| github-bot | checkout | pingcap-git-clone |
| build-reader | build-binaries | pingcap-build-binaries-linux |
| oci-writer | build-images | pingcap-build-images |

With PingCAP-QE/ci#5719, Linux builds publish binaries and images in `build-images`. With
`push=false` the pipeline skips this task and schedules no writer Pod.
Admission rejects `oci-writer` for the retired `publish-binaries` pipeline
task and the corresponding `pingcap-publish-binaries` TaskRun.

The direct multi-arch-image-collect TaskRun comes from the listener with
`oci-writer`. Other protected TaskRuns require a controller
owner and the pipelines controller principal. Build run creation from a CLI with
these accounts is intentionally denied. Use the trusted trigger for reruns.
Keep Task, Pipeline, Trigger and admission configuration changes restricted
to deployment administrators. The listener SA is shared across listeners.
These checks do not authenticate event contents, constrain registry paths
or sandbox a builder.

After reconciliation check all policies are Ready. Verify a public ctl build,
a private build, a GSA build and a multi-arch collection through real listeners.
Check cancellation and controller metadata updates. Verify that ordinary
identities cannot select a protected SA or mount image-release-cred. Confirm
only `oci-writer` mounts release credentials. The retired `image-releaser`
name stays protected so PipelineRuns, TaskRuns and Pods cannot select it
even if the account is recreated.
If verification fails, stop new runs and restore the last known templates
before reverting policy or authorizing new accounts.

## TiBuild publisher

The build listener assigns `tibuild-publisher` to `deliver-binaries` on
Linux and Darwin Mac, and `deliver-images` on Linux. Only the pipelines
controller can start those local delivery TaskRuns under a PipelineRun.
The listener also starts the two direct TiDB X notification TaskRuns.
Build, copy, arbitrary direct runs and global account overrides must fail.
The account needs its projected token to authenticate to TiBuild.

Deploy the TiBuild API with `authorization.allow_routes` support before
applying the scoped grant. Check both delivery tasks and both notification
tasks against the four POST routes in the GCP TiBuild configuration.

## Manual GA releases

Install the `ee-cd-ga-release` ValidatingAdmissionPolicy and binding in
`tekton-setup` before reconciling `tekton-configs`. The API server checks
the caller can update the named `ee-cd/pingcap-release-ga` Pipeline as well
as create PipelineRuns. No new RBAC grant is needed. System identities,
including the build listener, cannot start GA.

Kyverno checks the local pipeline reference and all nine task assignments
at creation. Only the tagger and six offline package writers get `oci-writer`.
Only the two existing delivery Tasks get `tibuild-publisher`. The controller
may still update metadata and cancel runs without repeating the caller check.

Check both permissions in the release operator's own GCP context. Both
commands must return `yes` before starting a run.

```sh
kubectl auth can-i create pipelineruns.tekton.dev -n ee-cd
kubectl auth can-i update pipelines.tekton.dev/pingcap-release-ga -n ee-cd
```

If `ee-cd-ga-release` denies a run, check the active context and the
operator's existing permissions. For a `bind-tekton-pipeline-identities`
denial, check the task names and accounts against the synced Pipeline.

After both repositories sync, use the manual launch instructions in
`PingCAP-QE/ci/tekton/README.md`. With the same generated run, check
`kubectl create --dry-run=server -f ga.yaml` succeeds for a release manager
and fails for a user who can only create PipelineRuns. Remove a delivery
binding and verify even the manager is denied. Kyverno CLI tests cover the
task assignments only. The named permission check requires an API server.
On rollback, restore the restrictive Kyverno policy before removing the
API server policy or its binding.
