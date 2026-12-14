# Dashboard extensions

The CronJobs extension uses the Dashboard's operator-managed cluster-wide
read-only access, with an additional read-only grant for CronJobs.

`reporting-rbac.yaml`, introduced in #3096, retains the Kyverno reports
controller's `get`, `list` and `watch` permissions on ClusterRoleBindings.
No write or bind permissions are granted.
