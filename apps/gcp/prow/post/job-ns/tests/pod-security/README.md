# Prow job Pod admission

The TKE worker enforces Kubernetes baseline directly. GKE audits and warns
at baseline and uses the namespaced Kyverno policy to deny violations,
including in init and ephemeral containers. Compare the rules with the
[baseline controls](https://kubernetes.io/docs/concepts/security/pod-security-standards/#baseline)
at each GKE upgrade. Review native audit reports for drift.

Only the Prow controller may create the nine `pingcap/tidb-operator`
presubmits with a privileged DinD sidecar. The eight release-1.x kind jobs
also need the host modules and cgroup directories. These jobs still have
node-level access through Docker. Review changes to their configuration
and update the fixture when the daemon contract changes. Once these jobs
can run without privilege or host mounts, enforce native baseline on GKE
and remove this exception.

Run `kyverno test tests/pod-security` from `post/job-ns`. Before merging,
check the live worker namespaces with
`kubectl label --overwrite --dry-run=server ns prow-test-pods pod-security.kubernetes.io/enforce=baseline`.
Compare the nine job specs in `PingCAP-QE/ci/prow-jobs/pingcap/tidb-operator`
with the exception even if none of those Pods are currently running.

## Updating the exception

1. On a Kubernetes minor upgrade, compare the target release of
   `k8s.io/pod-security-admission/policy` with the validations, including
   versioned SELinux and sysctl lists. Add a failing fixture in
   `ordinary.yaml` for any newly denied field before updating the policy.
2. For a DinD change, compare the rendered Pod with `operator.yaml`.
   Check the exact controller, job, init command, environment, privilege
   and mounts. Keep unrelated jobs outside the exception. Coordinate the
   policy rollout before switching the corresponding jobs.
3. From `post/job-ns`, run the tests above and replay exported Pod fixtures
   with `kyverno apply restrict-pod-security.yaml -r <pods.yaml> -u tests/pod-security/controller/user.yaml`.
   Repeat with `other/user.yaml` under the same test directory. Privileged
   fixtures must fail for the second identity. Check a modified host path
   and an extra privileged container also fail for the controller.
