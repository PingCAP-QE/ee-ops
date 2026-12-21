# Trusted Jenkins readers

The Tencent Jenkins post overlay installs a dedicated Helm release in
`jenkins-reader-system`. The chart creates the `jenkins-reader-scheduler`
ServiceAccount and uses its projected Pod token. Only that controller may
create `github-reader` agents in `jenkins-{tidb,tiflash,tiflow}-reader`.
Each cloud has an exclusive project label. All three projects trust the
same administrators. Labels select agents and grant no access.

The controller has zero executors, local administrator authentication, no
shared credentials, no external route, and no SCM or PR discovery. It
reconstructs its jobs on startup. Its ephemeral home discards build history.
Use port forwarding to service/reader-jenkins on port 8080. Run only fixed,
reviewed checkout jobs here. Do not run PR Jenkinsfiles, user-provided
commands, or builds on these agents. Keep repository selection in reviewed
job definitions. Pass only the required outputs to untrusted builds.

## Tencent rollout

1. Drain staging agents in the three legacy production namespaces before the
   Tencent RoleBinding change. Keep the three reader accounts in their dedicated namespaces.
2. Confirm HelmRelease reader is Ready, all three admission policies are
   enforced, and only the scheduler can create Pods in reader namespaces.
   Check both shared controllers lack create, patch, update, exec, attach,
   ephemeral container, token and impersonation access. Verify WebSocket
   connectivity and network policy enforcement.
3. Run each manual PROJECT-reader-check job. Check Pod namespace, SA,
   controller identity in audit logs, and controller cleanup. These jobs
   make no token requests. The scheduler requires no GitHub permissions.
4. After isolation is verified, use project-specific Broker rules for the
   new namespaces only. Validate a fixed private checkout and a denied
   cross-project read before moving real tasks. Leave legacy default grants
   in place until all consumers in both clouds drain. The Broker policy is shared. Never redirect PR jobs to this controller.
5. To roll back, stop scheduling, revoke any new grants, drain agents and
   wait for token expiry before removing admission or namespace isolation.
