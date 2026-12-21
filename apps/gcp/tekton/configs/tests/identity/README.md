# Build identity admission

Flux sets the namespace to ee-cd. Install the policies before granting the
new reader access or switching templates. Run `kyverno test tests/identity`
from the configs directory. Tests use the EventListener, pipelines controller
and an unrelated identity against the same resources.

| Identity | Linux pipeline task | Local Task |
| --- | --- | --- |
| github-bot | checkout | pingcap-git-clone |
| build-reader | build-binaries | pingcap-build-binaries-linux |
| oci-writer | build-images | pingcap-build-images |
| image-releaser (temporary) | build-binaries, build-images, GSA deliver-images | pingcap-build-binaries-linux, pingcap-build-images, pingcap-deliver-images |

With PingCAP-QE/ci#5719, Linux builds publish binaries and images in `build-images`. With
`push=false` the pipeline skips this task and schedules no writer Pod.
Admission rejects `oci-writer` for the retired `publish-binaries` pipeline
task and the corresponding `pingcap-publish-binaries` TaskRun.

The direct multi-arch-image-collect TaskRun comes from the listener with the
current or replacement writer. Other protected TaskRuns require a controller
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
only the legacy writer or oci-writer mounts release credentials. Keep the
legacy exceptions until old runs drain, then remove them with the old SA.
If verification fails, stop new runs and restore the last known templates
before reverting policy or authorizing new accounts.
