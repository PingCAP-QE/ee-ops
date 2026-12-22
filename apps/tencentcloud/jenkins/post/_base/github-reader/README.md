# Tencent Jenkins reader rollout

Production and staging share the ordinary agent roles in tidb, tiflow and
tiflash. Staging keeps these namespaces in agent garbage collection so an
upgrade can exercise scheduling, exec and cleanup before production.

Only production can create a github-reader Pod. Staging cannot update,
delete or connect to one. The guard checks the stored Pod for writes and
looks up the target Pod in the policy namespace for CONNECT. A failed
lookup blocks the connection. Pod inspection and logs remain readable
through the shared role. Ordinary agents still use the default SA and its
existing Broker grants.

Run `kyverno test tests` for creation cases. After both Jenkins Flux
reconciliations, check the policies are Ready in all three projects.
With disposable agents, verify staging can create, exec into and garbage
collect an ordinary agent. Verify staging cannot create a reader or patch,
delete or exec into a production reader probe. RBAC checks alone do not
exercise admission.

## Production build rollout

Keep the implicit tisys library on main. Its pod_label helper must match the
production Run and the exact readTrusted build template. The admission check
independently requires the production controller and checks the Kubernetes
plugin runUrl, namespace, post-mutation images and volumes. The annotation is
a consistency check, not proof of job identity. Production administrators,
controller code, the shared library and the job definitions on main are trusted.
Restrict Replay, Configure and access to that controller accordingly.

The initial set covers TiDB release-8.5 build and unit tests, four TiDB
trunk jobs, eleven TiCDC/TiFlow build templates and TiFlash next-gen columnar.
Keep the agent tag aligned with the production Jenkins plugin on upgrades.
Stage the new tag in admission before rolling the production controller.

Only golang or runner mounts a rotating 600-second token at the existing
AskPass path. The broker uses TokenReview with the API server audience.
All code running in that worker can use the project reader grant, including
PR build scripts. Confirm this trust boundary before granting access.
Do not use this profile for jobs requiring checkout-only isolation.
The single-container probe remains tokenless.

1. Reconcile production JCasC and admission first. Confirm staging still
   schedules ordinary agents and cannot create or connect to readers.
2. Separately authorize only the reviewed project repositories for each
   reader and verify both Broker replicas. This change grants no access.
3. Roll out the library after grants are live. Run cold builds in each
   project and check the actual caller in the Broker logs. Verify that
   test Pods remain ordinary and that jnlp and utils lack the projection.
4. Keep default grants until remaining jobs and infrequent builds have
   migrated. Revert the library first on failure. Let reader builds drain
   before removing grants or restoring the probe-only policy.
