# Prow job GitHub credentials

Baseline is PingCAP-QE/ci cc1a8145d. Counting jobs after resolving YAML merges
and aliases gives 37 consumers of the job namespace Secret (23 default, 14
explicit TKE). Count a job only once even if both decoration and a container
use it. The unused pingcap-inc/tidb Kubernetes anchor contributes zero.
This inventory excludes control-plane credentials.

## First rollout (six default-cluster postsubmits)

Each row needs one GitHub App installation covering the target and both
`contents: write` and `pull_requests: write` in the **same** rule. The latter
also permits [labeling a PR](https://docs.github.com/en/rest/issues/labels#add-labels-to-an-issue).
Grant no separate issues write permission. The source repository in the
admission policy is not necessarily the repository the job updates.

| ServiceAccount in prow-test-pods | Write target | Operation |
| --- | --- | --- |
| prow-owners-tidb | pingcap/tidb | sync OWNERS to release branches |
| prow-owners-tiflash | pingcap/tiflash | same |
| prow-owners-ticdc | pingcap/ticdc | same |
| prow-owners-tiflow | pingcap/tiflow | same |
| prow-gomod-tiflow | pingcap/ticdc | update TiFlow dependency |
| prow-gomod-tidb | pingcap-inc/enterprise-plugin | sync Go modules, including a separate contents read request for private checkout |

1. Sync the GCP job namespace. Check the policy is ready and a forged Pod
   cannot select a writer. Confirm the default build cluster authenticates
   Pod creation as `system:serviceaccount:prow:prow-pcm`. The policy assumes
   trusted ProwJob creation and reviewed postsubmit definitions.
2. The broker reads the externally managed `github-token-broker-policy`.
   Append one entry per row under its existing rules, following this example.
   Check for overlapping broader rules and confirm the gateway permits each
   caller. Do not grant the default SA write access.

   ```yaml
   - caller:
       namespace: prow-test-pods
       service_account: prow-owners-tidb
     allow:
       - owner: pingcap
         repositories: [tidb]
         max_permissions:
           contents: write
           pull_requests: write
   ```

3. Verify policy refresh and App coverage before deploying CI. Check issuance
   for each target and rejection for a different private repo or extra write
   permission. Check private checkout uses App credentials. Confirm PR creation,
   labels, bot-triggered checks and branch protection on the first runs.
   Roll back CI first, drain running jobs, then remove the external grants
   before retiring the identities and admission guard.

## TKE flaky reporters (14 periodics)

Each job authenticates to the TKE gateway using its profile's ServiceAccount
in `prow-test-pods`. Grant only `issues: write` on one repository per identity.
GCP reserves the same names because the clusters share the broker policy.
The TKE admission rule requires the Prow creator, periodic type and exact job.

| Account | Target | Jobs |
| --- | --- | ---: |
| prow-flaky-tidb | pingcap/tidb | 5 |
| prow-flaky-pd | tikv/pd | 5 |
| prow-flaky-cse | GitHub repository ID 492109999 | 4 |

The broker requires owner/name before GitHub can resolve a private ID.
Store that locator alone in `prow-flaky-cse-repository` in Secret Manager.
On rename, verify the ID, update the single-repo grant and locator together,
then check the ExternalSecret and both broker replicas before the next run.
A mismatch must stop the reporter before issue or email delivery.

After Flux sync, check both dedicated webhooks, the TKE ServiceAccounts,
the GCP name reservation and denial of mismatched jobs. Verify single-repo
issuance and denial of extra permissions through the TKE gateway before
enabling the jobs. On rollback, revert the CI jobs and remove the three
broker rules before retiring these identities. The CSE collector now has a separate GCP reader.

## GCP Monitoring snapshot updates (six periodics)

Grant both accounts below `contents: write` and `pull_requests: write` on
`pingcap/monitoring` only. Grant both gateway invocation rights. The two
profiles use the same generator, which accepts one read token per run.

| Account | Snapshot read token | Scheduled targets |
| --- | --- | --- |
| prow-monitoring-master | Additional single-repository contents read on the private component listed in master monitoring.yaml | master |
| prow-monitoring-release | contents read on pingcap/monitoring | 9.0 beta, 8.5, 8.1, 7.5, 7.1 |

Public inputs need no additional grants. Check the private component uses
an App installation token before enabling master. Verify the release identity
cannot read it. The jobs request a separate writer only for changed snapshots.
Test both admission profiles with `scripts/check_prow_broker_admission.sh`.
On rollback, revert CI and drain active jobs before withdrawing the grants.

## Final 11 jobs after the Monitoring rollout

Each row below binds one GCP account to one job. Reserve all names on TKE.
Verify single-repository issuance and denied requests before enabling each job.
Roll back the job first, then withdraw grants after running Pods exit.

| Account | Job |
| --- | --- |
| prow-community-pingcap | pingcap/community/create-updating-owners-pr |
| prow-community-tikv | tikv/community/create-updating-owners-pr |
| prow-community-85 | pingcap/community/create-updating-owners-pr-tidb-85 |
| prow-ng-main | pingcap/ng-monitoring/update-submodule-main-branch |
| prow-ng-release | pingcap/ng-monitoring/update-submodule-release-branches |
| prow-enterprise-submodule | pingcap-inc/enterprise-extensions/push-update-submodule-in-tidb |
| prow-tidb-test-merge | pingcap/tidb/auto-handle-tidb-test-pr |
| prow-config-labels | ti-community-infra/configs/post-configs-label-sync |
| prow-community-stale | periodic-ti-community-infra-stale |
| prow-community-rotten | periodic-ti-community-infra-rotten |
| prow-collect-cse | periodic-collect-case-runs-cse |


Both GCP broker replicas loaded the reviewed grants. Check the target list
against active membership repositories before adding an OWNERS destination.
The lifecycle jobs use the JSON array of repository names in
`prow-community-lifecycle-repositories` to avoid publishing private names.
Keep it in sync with both caller grants. Label sync groups the explicit
targets by installation. Each reader receives only its own token file.
The job namespace no longer receives a copy of the shared PAT.

| Jobs | Count | Target and migration constraints |
| --- | ---: | --- |
| periodic-collect-case-runs-cse | 1 | ID 492109999, actions read for runs and artifact downloads. |
| create-updating-owners-pr* | 3 | Read pingcap/community or tikv/community membership. Mint contents and pull_requests write separately for each reviewed destination from membership data, including pingcap/tidb release-8.5. |
| update-submodule-* and push-update-submodule-in-tidb | 3 | Read pingcap/ng-monitoring or pingcap-inc/enterprise-extensions contents. Write contents and pull_requests on pingcap/monitoring or pingcap/tidb respectively. Split source and destination clients. |
| auto-handle-tidb-test-pr | 1 | Read pingcap/tidb PRs and commits. Comment on PRs and merge in PingCAP-QE/tidb-test with pull_requests and contents write. Check merge policy for the App identity. |
| post-configs-label-sync | 1 | Issues write for the 12 explicit targets across pingcap, tikv and ti-community-infra. Partition the file-based client by installation and repository. |
| periodic-ti-community-infra-stale and -rotten | 2 | Issues write for the 14 reviewed repositories. Keep a single search and a ten-comment ceiling per job. |

## Retirement

All 37 jobs migrated by PingCAP-QE/ci#5731. The two job namespaces no
longer sync `github-token`. Keep the admission rules as regression guards.
The source PAT still serves Jenkins, Tekton, TiBuild and the Prow control
plane. Follow [the coordinated rotation procedure](credential-rotation/github-bot.md)
before revoking it. Do not restore it in a job namespace.

Both clusters reserve GCS mounts for the Prow uploader images. When
upgrading those images, allow both versions before rolling the controller
and retire the old versions after the last Pod drains. The GCP reader
exception is restricted to the controller and the CI image verification job.
