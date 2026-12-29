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
owner and the pipelines controller principal. Run creation from a CLI with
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
The account authenticates to TiBuild with a projected token for audience
`tibuild` mounted at `/var/run/secrets/tibuild/token`. The default Kubernetes
API token is not a TiBuild credential.

Before restricting the server audience, confirm that both
`tekton-config-step-actions` and `tekton-config-tasks` have reconciled the
caller migration and that earlier delivery and notification TaskRuns have
finished. Verify the same projection and token path on ChatOps. On rollback,
restore the server's dual-audience configuration and roll the API before
reverting any callers.

Deploy the TiBuild API with `authorization.allow_routes` support before
applying the scoped grant. Check both delivery tasks and both notification
tasks against the four POST routes in the GCP TiBuild configuration.
