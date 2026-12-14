# Dashboard tenant access

The GCP Dashboard is read-only and displays only `ee-cd`. Its generic resource
extensions expose CronJobs and Jobs (`batch/v1`) and MacBuilds
(`tibuild.pingcap.net/v1alpha1`), including their resource YAML.

`--namespaces=ee-cd` and `--default-namespace=ee-cd` configure the UI; Kubernetes
RBAC enforces the scope even for direct API requests. Pipeline, Task,
PipelineRun, TaskRun, CronJob, Job and MacBuild access is limited to `ee-cd`.
Pod logs, events and Triggers are also scoped to `ee-cd`. Extension definitions
live in `ee-cd` too: Dashboard v0.60.0 loads them from the first configured
tenant namespace. The operator's backend role retains cluster-wide CRD discovery.

Operator v0.77.0 does not support RBAC overrides in `dashboard.options`.
`rbac.yaml` therefore clears the three existing tenant ClusterRoleBindings and
binds read-only roles in `ee-cd`. The Kyverno admission policy removes only the
Dashboard ServiceAccount from those same bindings if the operator updates or
recreates them. Other subjects and the backend discovery binding are preserved.
Flux and the operator share these three bindings; keep their role references
aligned when upgrading the operator. The old CronJob ClusterRole and
ClusterRoleBinding are removed by Flux pruning.

Kyverno v1.18.2 checks the reports controller's resource-read permissions when
computing MutatingPolicy readiness, even for admission-only policies.
`reporting-rbac.yaml` grants that controller `get`, `list` and `watch` on
ClusterRoleBindings through its aggregated role. These reads are cluster-wide
because the readiness checks do not specify resource names. No write or bind
permissions are granted, and Dashboard permissions are unchanged.

## Validation

```sh
kustomize build apps/gcp/tekton/dashboard-ext
kyverno test apps/gcp/tekton/dashboard-ext/tests
```

After Flux reconciles `tekton-setup` and `tekton-dashboard-ext`, check that the
policy is Ready and the Dashboard's namespace selector offers only `ee-cd`.
Open Pipelines, Tasks, PipelineRuns, TaskRuns and all three extension pages.
Check API permissions independently of the UI:

```sh
kubectl get mutatingpolicy restrict-tekton-dashboard-bindings
for verb in get list watch; do
  # Expected: yes for all three reporting reads.
  kubectl auth can-i "$verb" clusterrolebindings \
    --as=system:serviceaccount:infra:kyverno-reports-controller
done
for resource in pipelines.tekton.dev tasks.tekton.dev pipelineruns.tekton.dev \
  taskruns.tekton.dev cronjobs.batch jobs.batch macbuilds.tibuild.pingcap.net; do
  # Expected: yes in ee-cd; no in default; no across all namespaces.
  kubectl auth can-i list "$resource" -n ee-cd \
    --as=system:serviceaccount:tekton-pipelines:tekton-dashboard
  kubectl auth can-i list "$resource" -n default \
    --as=system:serviceaccount:tekton-pipelines:tekton-dashboard
  kubectl auth can-i list "$resource" --all-namespaces \
    --as=system:serviceaccount:tekton-pipelines:tekton-dashboard
done
```

The test fixtures cover removal of cluster-wide grants, preservation of other
subjects, already restricted bindings, a same-named ServiceAccount in another
namespace, and exclusion of backend/unrelated bindings.
