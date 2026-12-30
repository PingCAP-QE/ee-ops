# TKE Jenkins CPU scaling

Use **one** overlay for each controller in the parent release. Only the
staging observer is wired into Flux in this change. The observer has two
named GET permissions. Active mode adds both the explicit `--apply` switch
and PATCH on that Pod's resize subresource. The service account cannot
delete or evict Pods, update the StatefulSet or read secrets. Kubernetes
RBAC cannot restrict fields within resize. The implementation only replaces
the two CPU leaves after testing UID, resource version and container name.

| Controller | Startup request / limit | Ordered steps in cores |
| --- | --- | --- |
| staging | 1 / 2 | 0.5 / 1.5, 1 / 2, 1.5 / 2 |
| production | 4 / 8 | 2 / 8, 4 / 10, 6 / 12, 8 / 14 |

Every 30 seconds the scaler reads the named Pod and Metrics API sample.
It uses only the Jenkins container, excluding the reload sidecar. A new
Pod starts with the Helm budget. Production at 4 / 8 enters the ladder at
the 4-core request. A resize changes the Pod only. It does not change JVM
startup ergonomics. Compare actual CPU usage, CFS throttling, queue latency,
agent connections and GC under comparable workloads.

- Move up one step after 120 s at or above 75% of the current limit or
  125% of the request. No Jenkins API dependency on this path. Node and
  cgroup statistics remain external validation signals. The scaler has no
  permission to proxy kubelet metrics.
- Move down one step after 30 min continuously below 70% of the **next
  lower request**, with a successful empty Jenkins queue response in under
  two seconds on every low sample. No Jenkins credentials are used.
- Missing or stale data, errors, restarts, manual changes outside the
  ladder, a resize already in progress or an unready Pod prevent writes.
  Sample timestamps govern the window. Restarting the scaler resets it.
  A deferred resize can remain pending if the node lacks headroom. Inspect
  Pod conditions and events. Do not evict the singleton to make room.

## Promotion and rollback

1. Test with `python3 -m unittest discover -s scripts/tests -p test_tke_jenkins_scaler.py`.
   Check `kustomize build` for the selected overlay. Observe staging for
   24–48 hours, including a busy period. Inspect the Deployment logs for
   target pairs in millicores, repeated holds and long gaps in sample time.
2. Verify the new installer request, controller readiness, non-expiring
   NodeClaim, CPU headroom and no competing autoscaler. Ensure every Pod
   restart policy for CPU is NotRequired. Replace `cpu-scaler/staging` with
   `cpu-scaler/staging-active` in a reviewed change. Update the Flux routing
   regression to reflect that promotion and verify UID, CPU cgroups, restart
   count, queue and a running Pipeline through the change.
3. Only after controller migration, repeat with `cpu-scaler/prod` and
   subsequently `cpu-scaler/prod-active`. Keep the observer and writer
   mutually exclusive. Require a production load review before enabling writes.
4. Revert to the observer to revoke patch and stop writes. Check that the
   rollout finished. This leaves the last applied CPU in place. If needed,
   restore the release's startup pair via the resize subresource after
   checking the live Pod revision, UID and available capacity. Verify actual
   resources in container status. No restart is needed for this rollback.
