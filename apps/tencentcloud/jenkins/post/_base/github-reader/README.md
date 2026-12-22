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

The reader has no Broker grant. Keep the pinned, tokenless probe until a
trusted checkout and its output boundary are reviewed. Production retains
exec access and can schedule arbitrary jobs.
